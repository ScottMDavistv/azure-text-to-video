#!/usr/bin/python3
# Sandbox-only stand-in for Azure Resource Manager Role Assignments - Get By ID, on
# https://management.azure.com (hosts entry + test CA). Reads the same state and faults as the fake az.
import base64, json, os, ssl, http.server
D = '/tmp/b7w'
OWNER = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; T = '773e9051-c546-4b75-9432-90f4f8242660'
_b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
TOKEN = _b({'alg': 'none'}) + '.' + _b({'oid': OWNER, 'tid': T}) + '.sig'   # the exact fixture token the fake az issues
def faults():
    return open(D + '/faults').read().split() if os.path.exists(D + '/faults') else []
def take(name):
    f = faults()
    if name in f:
        f.remove(name); open(D + '/faults', 'w').write(' '.join(f)); return True
    return False
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body):
        b = body.encode(); self.send_response(code); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        exact = self.headers.get('Authorization', '') == 'Bearer ' + TOKEN
        open(D + '/arm-calls', 'a').write(self.path + ' auth=' + ('exact' if exact else 'WRONG') + '\n')
        if 'arm-hang' in faults():
            import time; time.sleep(15)   # v19: a stalled ARM read (never consumed)
        if not exact:
            return self.send(401, '{"error":{"code":"InvalidAuthenticationToken"}}')
        i = self.path.split('?')[0]
        st = json.load(open(D + '/state.json')) if os.path.exists(D + '/state.json') else []
        rows = [r for r in st if r['id'].lower() == i.lower()]
        nf = '{"error":{"code":"RoleAssignmentNotFound","message":"The role assignment is not found."}}'
        if os.path.exists(D + '/after-delete'):
            mode = open(D + '/after-delete').read().strip(); open(D + '/faults', 'a').write(' ' + mode)

        if take('get-404-nan'): return self.send(404, '{"error":{"code":"RoleAssignmentNotFound","retry":NaN}}')
        if take('get-redirect'):
            self.send_response(302); self.send_header('Location', 'https://management.azure.com/redirected-elsewhere?api-version=2022-04-01')
            self.send_header('Content-Length', '0'); self.end_headers(); return
        if take('get-unknown'): return self.send(500, '{"error":{"code":"InternalServerError"}}')
        if take('get-garbage') or os.path.exists(D + '/deleted-marker'): return self.send(200, json.dumps({'id': i, 'properties': {}}))
        if take('get-dup-code'): return self.send(404, '{"error":{"code":"RoleAssignmentNotFound","code":"Other"}}')
        if take('get-dup-error'): return self.send(404, '{"error":{"code":"RoleAssignmentNotFound"},"error":{"code":"X"}}')
        if take('get-404-other'): return self.send(404, '{"error":{"code":"ResourceNotFound","details":[{"code":"RoleAssignmentNotFound"}]}}')
        if take('get-404-extra'): return self.send(404, '{"error":{"code":"RoleAssignmentNotFound"},"note":"x"}')
        if take('get-400-mention'): return self.send(400, '{"error":{"code":"RoleAssignmentNotFound"}}')
        if take('get-absent-once') or not rows: return self.send(404, nf)
        r = rows[0]
        self.send(200, json.dumps({'id': r['id'], 'name': r['name'], 'type': 'Microsoft.Authorization/roleAssignments',
            'properties': {k: r.get(k) for k in ('principalId', 'roleDefinitionId', 'scope', 'condition', 'conditionVersion')}}))
srv = http.server.ThreadingHTTPServer(('127.0.0.1', 443), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain('/tmp/b7tls/srv.crt', '/tmp/b7tls/srv.key')
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
