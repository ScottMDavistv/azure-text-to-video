"""R184 P15a (P13g checks + v5.2.4): in-image smoke check, run with --network none. Usage: python - <role>  (role: writer|worker|api).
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
OBS_SHA = "0d94b8b0f558b4cbc5fa374eac5daa029d64764f964b2017fc849afa78fd0cf2"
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
WANT_SHAPES = {'wan26-720p-10s': '9e0aa9260789a502bbd32241a7ad3b78d870f2d26a63344544975cabd864c629', 'wan26-720p-15s': 'ec98aee0287371580fea8bad6698342b41e78ab85f2d46664a8488c8c1c8cd85', 'wan26-720p-5s': 'e2ecc8c7b2f7e9b9a35df371cadbe4eb2be54025883d6237922d61435d6c63bb', 'happywan-720p-5s': 'adc8826689d4d553839c09068a5af776ed31d3e5f9dd27be9d2ab3d1d5467885', 'happywan-720p-10s': 'a47d07b29c3ea35e6eb9720f2b9c442e173175a765cdfad5fda42481213e175e', 'happywan-720p-15s': 'a7d49be5e515b67880dbf3e22e6204fa9e6115fbf2740b511c1cafb78b5d4263'}
SHAPES = json.loads('{"happywan-720p-10s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":10,"min":10,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":10,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":10},"happywan-720p-15s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":15,"min":15,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":15,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":15},"happywan-720p-5s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":5,"min":5,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":5,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":5},"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}')
HW = "alibaba/happy-wan/text-to-video"
check("contract_is_rev5", lambda: json.load(open(os.path.join(app, "ledger_writer_protocol.json")))["contractRevision"] == "v3-rev5-2026-12-26")
if role in ("writer", "worker"):
    check("shape_identities", lambda: {k: importlib.import_module("fal_capacity_ledger").spec_digest(v) for k, v in SHAPES.items()} == WANT_SHAPES)
if role == "writer":
    check("writer_models_that_can_be_approved", lambda: importlib.import_module("fal_capacity_ledger").RENDER_POLICY_ENDPOINTS == frozenset(
        {"wan/v2.6/text-to-video", HW, "alibaba/happy-wan/reference-to-video"}))
if role in ("api", "worker"):
    check("happywan_body_matches_shapes", lambda: importlib.import_module("ledger_studio").happywan_shapes() == {k: v for k, v in SHAPES.items() if v["endpoint"] == HW})
if role == "worker":
    check("happywan_file_check", lambda: callable(importlib.import_module("happywan_media").validate_happywan)
          and importlib.import_module("ledger_adopter").media_check("happywan-720p", None) is importlib.import_module("happywan_media").validate_happywan
          and importlib.import_module("ledger_adopter").media_check("wan26-720p", "wan") == "wan")
if role == "worker":
    check("happywan_price_floor", lambda: str(importlib.import_module("ledger_evidence_source")._tier_price(SHAPES["happywan-720p-10s"])[0]) == "0.10"
          and importlib.import_module("ledger_evidence_source")._tier_price(SHAPES["wan26-720p-10s"]) is None)
if role == "worker":
    check("fal_amount_text", lambda: str(importlib.import_module("ledger_evidence_source")._usd("0.500000000")) == "0.500000000"
          and importlib.import_module("ledger_evidence_source")._usd("0.5") is None and importlib.import_module("ledger_evidence_source")._usd("x") is None)
if role == "worker":
    def _v524():                                    # v5.2.4: look back over a whole plan; ask again only for a closed plan
        les, se = importlib.import_module("ledger_evidence_source"), importlib.import_module("ledger_settlement")
        n, t = [], [0.0]
        def call(name, body):
            if name == "pending_terminal_work":
                return 200, {"result": {"terminal": [], "finalize": []}}
            n.append(name)
            return (200, {"result": {"released": True}}) if len(n) == 3 else (422, {"code": "fence_not_releasable"})
        slow = lambda s: t.__setitem__(0, t[0] + s)
        won = se.v3_tick(call, plan_closed=lambda: True, sleep=slow, clock=lambda: t[0])["fence"] == {"released": True} and len(n) == 3
        n.clear()
        once = se.v3_tick(call, plan_closed=lambda: False, sleep=slow, clock=lambda: t[0])["fence"] == "fence_not_releasable" and len(n) == 1
        return les.PLAN_WINDOW.total_seconds() == 8 * 3600 and les.SWEEP_WINDOW.days == 30 and se.RELEASE_WAIT_SECONDS == 45 and won and once
    check("v524_prompt_close", _v524)
    check("v524_settlement_reads_the_plan_state", lambda: callable(importlib.import_module("ledger_jobs_main")._plan_closed))
    check("release_h1_no_hidden_subtotal", lambda: 'est.get("cost_subtotal") is not None' in open(os.path.join(app, "ledger_evidence_source.py")).read())
if role == "api":
    check("api_has_download_fix", lambda: callable(importlib.import_module("ledger_studio").verified_final))
ok = all(v for k, v in checks.items() if not k.endswith(".error"))
print(json.dumps({"role": role, "pass": ok, "checks": checks}, sort_keys=True))
sys.exit(0 if ok else 1)
