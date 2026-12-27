"""R184 P11m (P11l writer/api checks + P11k worker checks + observability and H2): in-image smoke check, run with --network none. Usage: python - <role>  (role: writer|worker|api).
Reads stdin-free; prints one JSON line; exit 0 only if every check passes. No network, no credentials."""
import importlib
import json
import os
import shutil
import subprocess
import sys

role = sys.argv[1]
local = os.environ.get("P5_LOCAL") == "1"          # offline rehearsal outside the image: skip image-only checks
checks = {}


def check(name, fn):
    try:
        checks[name] = bool(fn())
    except Exception as exc:                        # the check's failure, never a secret: nothing here reads one
        checks[name] = False
        checks[name + ".error"] = type(exc).__name__


app = "/app" if not local else os.getcwd()
sys.path.insert(0, app)
os.environ.setdefault("LEDGER_WRITER_AUTOSTART", "0")
check("contract_file", lambda: json.load(open(os.path.join(app, "ledger_writer_protocol.json")))["commands"])
check("no_wheelhouse_left", lambda: not os.path.exists("/tmp/v501-wheels")
      and not os.path.exists(os.path.join(app, "v501_wheelhouse.tar")))
check("no_operator_code", lambda: not any(os.path.exists(os.path.join(app, n + ".py")) for n in (
    "long_video_client", "long_video_dev_identity", "long_video_stack_setup")))
if not local and role != "api":                     # the API image has no USER line (same as the live API)
    check("uid_10001", lambda: os.getuid() == 10001)
mods = {"writer": ["ledger_writer_main", "ledger_writer_service", "fal_capacity_ledger"],
        "worker": ["ledger_client", "ledger_worker", "ledger_adopter", "ledger_adopter_main", "studio_vault_credentials",
                   "long_video_assembly"],
        "api": ["ledger_studio", "ledger_client", "ledger_payload_rows", "long_video_routes", "ledger_setup", "main"]}[role]
for m in mods:
    check("import." + m, lambda m=m: importlib.import_module(m) is not None)
if role == "writer":
    check("writer_has_no_worker_or_fal_code", lambda: not any(os.path.exists(os.path.join(app, n + ".py")) for n in (
        "ledger_worker", "ledger_adopter", "fal_one_clip", "studio_vault_credentials", "main")) or local)
if role == "worker" and not local:
    check("ffmpeg_pinned", lambda: subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True,
                                                  timeout=30).stdout.split("\n")[0].startswith("ffmpeg version 5.1.9"))
if role in ("worker", "api"):                       # 12-19 P7 finding: the platform's legacy MSI alias
    def _guard():
        import ledger_identity as li
        ep = "http://localhost:12356"
        li.require_managed_identity_backend({"IDENTITY_ENDPOINT": ep, "IDENTITY_HEADER": "h",
                                             "MSI_ENDPOINT": ep, "MSI_SECRET": "s"})
        try:
            li.require_managed_identity_backend({"IDENTITY_ENDPOINT": ep, "IDENTITY_HEADER": "h",
                                                 "MSI_ENDPOINT": "http://localhost:1", "MSI_SECRET": "s"})
        except li.LedgerConfigError:
            return True
        return False
    check("identity_guard_platform_alias", _guard)
if role == "worker":                                # P11h: the collector stays under Fal's rate limit
    def _p11h():
        import inspect
        les = importlib.import_module("ledger_evidence_source")
        return (les.RATE_LIMIT_WAIT == 6 and "sleep" in inspect.signature(les.FalReader.__init__).parameters
                and hasattr(les.FalEvidenceSource, "_plan_tick") and hasattr(les.FalEvidenceSource, "_estimates"))
    check("collector_rate_limit_code", _p11h)
    def _p11i():
        les = importlib.import_module("ledger_evidence_source")
        return les._unit("seconds") == "second" and les._unit("requests") == "request" and les._unit("tokens") == "tokens"
    check("collector_list_price_fallback", _p11i)
    def _p11j():
        v = importlib.import_module("studio_vault_credentials")
        ok = v._render_secrets({"STUDIO_FAL_RENDER_SECRET_NAME": "team-fal-render"}) == (("team-fal-render", "STUDIO_FAL_RENDER_SECRET_VERSION"),)
        try:
            v._render_secrets({"STUDIO_FAL_RENDER_SECRET_NAME": "fal-requests-read"})
            return False
        except ValueError:
            return ok and v._render_secrets({}) == (("fal-render", "STUDIO_FAL_RENDER_SECRET_VERSION"),)
    check("render_secret_name_setting", _p11j)
    def _p11k():                                    # 3e17428: team read keys get their own secrets
        v = importlib.import_module("studio_vault_credentials")
        env = {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "team-fal-billing-read",
               "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "team-fal-requests-read"}
        got = v._read_secrets(env, v._COLLECTOR)
        ok = [n for n, _ in got] == ["team-fal-billing-read", "team-fal-requests-read"]
        ok = ok and [n for n, _ in v._read_secrets({}, v._COLLECTOR)] == ["fal-billing-read", "fal-requests-read"]
        for bad in ({"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "fal-render"},
                    {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "team-fal-render", "STUDIO_FAL_RENDER_SECRET_NAME": "team-fal-render"},
                    {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "x", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "x"},
                    {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "Bad_Name"}):
            try:
                v._read_secrets(bad, v._COLLECTOR)
                return False
            except ValueError:
                pass
        return ok
    check("read_secret_name_settings", _p11k)
    check("import.ledger_jobs_main", lambda: importlib.import_module("ledger_jobs_main").collector_main is not None)
if role == "writer":                                # P11: the setup path (owner_preview, create-only account)
    check("writer_accepts_billing_preset_models_list", lambda: bool(importlib.import_module("fal_capacity_ledger").Ledger.READ_ONLY_PERMISSION.fullmatch("models:list"))
          and not importlib.import_module("fal_capacity_ledger").Ledger.READ_ONLY_PERMISSION.fullmatch("models:submit"))
    check("writer_owner_token_max_age_10_min", lambda: importlib.import_module("fal_capacity_ledger").OWNER_TOKEN_MAX_AGE.total_seconds() == 600
          and json.load(open(os.path.join(app, "ledger_writer_protocol.json")))["limits"]["ownerTokenMaxAgeSeconds"] == 600)
    check("writer_attest_window_10_min", lambda: importlib.import_module("fal_capacity_ledger").ATTEST_EVIDENCE_MAX_AGE.total_seconds() == 600
          and importlib.import_module("fal_capacity_ledger").ATTEST_EVIDENCE_MAX_GENS == 15
          and hasattr(importlib.import_module("fal_capacity_ledger").Ledger, "_recon_gen")
          and "ev:tick:d-" in open(os.path.join(app, "fal_capacity_ledger.py")).read().split("def _recon_evidence")[1].split("def _recon_gen")[0])
    check("writer_has_owner_preview", lambda: hasattr(importlib.import_module("fal_capacity_ledger").Ledger, "owner_preview")
          and hasattr(importlib.import_module("fal_capacity_ledger").Ledger, "ensure_account"))
    check("contract_has_owner_preview_and_identities", lambda: "owner_preview" in json.load(open(os.path.join(app, "ledger_writer_protocol.json")))["readTypes"]
          and "dashboard_key_id_fp" in json.load(open(os.path.join(app, "ledger_writer_protocol.json")))["commands"]["record_activation"]["required"])
if role == "api":
    check("api_setup_module_without_ledger_engine", lambda: not os.path.exists(os.path.join(app, "fal_capacity_ledger.py")) or local)
    check("api_has_setup_routes", lambda: any("/ledger/setup/" in p for p in importlib.import_module("main").app.openapi()["paths"]))
    check("api_has_no_ffmpeg", lambda: shutil.which("ffmpeg") is None or local)
OBS_SHA = "4fbdc686654aaf4bb69962be27c9f8b500e9b34fde945038399db0da84d6ebf4"
import hashlib
check("diagnostic_module_is_the_reviewed_file", lambda: hashlib.sha256(open(os.path.join(app, "r184_observability.py"), "rb").read()).hexdigest() == OBS_SHA)
def _pipe():                                        # an event reaches a real stderr pipe, and an unknown field does not
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import r184_observability as d; "
                        "d.emit('startup', service='smoke', stage='ready', token='must_not_appear')" % app],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    e = json.loads(r.stderr.strip())
    return e["event"] == "r184.startup" and e["service"] == "smoke" and "must_not_appear" not in r.stderr
check("diagnostic_event_reaches_a_pipe", _pipe)
if role == "writer":
    def _h2():
        led = importlib.import_module("fal_capacity_ledger").Ledger
        seen = []
        class T:
            def query_entities(self, query_filter):
                seen.append(query_filter)
                return [{"RowKey": "item:a"}, {"RowKey": "itemx"}]
        o = object.__new__(led); o.t, o.pk = T(), "p"
        return o._rows("item:") == [{"RowKey": "item:a"}] and seen == ["PartitionKey eq 'p' and RowKey ge 'item:' and RowKey lt 'item;'"]
    check("ledger_reads_only_the_prefix_range", _h2)
    check("latest_evidence_limit_2_min", lambda: "max_age=timedelta(minutes=2)" in open(os.path.join(app, "fal_capacity_ledger.py")).read().split("def _recon_evidence")[1].split("def _recon_gen")[0])
    check("challenge_life_15_min", lambda: "timedelta(minutes=15)" in open(os.path.join(app, "fal_capacity_ledger.py")).read().split("def activation_challenge")[1].split("def _open_challenge")[0])
if role == "worker":
    check("attestation_entry_points", lambda: callable(importlib.import_module("ledger_worker_main").attest_render_main)
          and callable(importlib.import_module("ledger_jobs_main").collector_attest_entry))
ok = all(v for k, v in checks.items() if not k.endswith(".error"))
print(json.dumps({"role": role, "pass": ok, "checks": checks}, sort_keys=True))
sys.exit(0 if ok else 1)
