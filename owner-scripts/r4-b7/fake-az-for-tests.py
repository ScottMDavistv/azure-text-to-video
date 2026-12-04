#!/usr/bin/python3
import json, sys, os, base64
args = sys.argv[1:]; D = '/tmp/b7w'; S = D + '/state.json'; R = D + '/roles.json'; F = D + '/faults'
st = json.load(open(S)) if os.path.exists(S) else []
roles = json.load(open(R)) if os.path.exists(R) else []
faults = open(F).read().split() if os.path.exists(F) else []
open(D + '/calls', 'a').write(' '.join(args) + '\n')
if 'az-hang' in faults:
    import time; time.sleep(600)   # v19: a stalled Azure CLI call (never consumed)
def opt(n): return args[args.index(n) + 1] if n in args else None
def save(): json.dump(st, open(S, 'w')); json.dump(roles, open(R, 'w'))
def fault(name):
    if name in faults:
        faults.remove(name); open(F, 'w').write(' '.join(faults)); return True
    return False
OWNER = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; T = '773e9051-c546-4b75-9432-90f4f8242660'
j = ' '.join(args)
if args[:1] == ['--version']: print('azure-cli                         2.94.0')
elif j.startswith('account show --query tenantId'):
    if os.path.exists(D + '/loggedin'): print(T)
    else: sys.exit(1)
elif args[:1] == ['login']: open(D + '/loggedin', 'w').close()
elif args[:2] == ['account', 'set']: pass
elif args[:3] == ['ad', 'signed-in-user', 'show']: print(OWNER)
elif args[:3] == ['role', 'definition', 'list']:
    rows = [r for r in roles if r['roleName'] == opt('--name') or r['name'] == opt('--name')]
    if '--query' in args: print(len(rows))
    else: print(json.dumps(rows))
elif args[:3] == ['role', 'definition', 'create']:
    d = json.load(open(opt('--role-definition')[1:]))
    name = '11111111-aaaa-4bbb-8ccc-%012d' % (sum(1 for r in roles if r.get('roleType') == 'CustomRole') + 1)
    if fault('define-wrong'): d['DataActions'] = d['DataActions'] + ['Microsoft.Storage/storageAccounts/blobServices/containers/blobs/delete']
    roles.append({'name': name, 'roleName': d['Name'], 'roleType': 'CustomRole', 'assignableScopes': d['AssignableScopes'],
                  'permissions': [{'actions': d['Actions'], 'notActions': d['NotActions'], 'dataActions': d['DataActions'], 'notDataActions': d['NotDataActions']}]})
    save()
elif args[:3] == ['role', 'assignment', 'list']:
    if fault('list-fail'): sys.exit(1)
    sc = opt('--scope')
    if '--all' in args: rows = st
    elif '--include-inherited' in args: rows = [r for r in st if r['scope'].lower() == sc.lower() or sc.lower().startswith(r['scope'].lower() + '/')]   # ARM scope IDs are case-insensitive
    else: rows = [r for r in st if r['scope'] == sc]
    if opt('--assignee'): rows = [r for r in rows if r.get('principalId') == opt('--assignee')]
    if 'no-owner-read' in faults: rows = [r for r in rows if not r.get('roleDefinitionId', '').endswith('8e3af657-a8ff-443c-a75c-2fe8c4bcb635')]
    print(json.dumps(rows))
elif args[:3] == ['role', 'assignment', 'create']:
    if 'create-hang' in faults:
        import time; time.sleep(600)   # 0026 round (M-03): a stalled grant create
    if fault('create-fail'): sys.exit(1)
    if fault('create-fail-other'):
        sc=opt('--scope'); st.append({'id': sc + '/providers/Microsoft.Authorization/roleAssignments/other', 'name': 'other', 'principalId': opt('--assignee-object-id'),
            'roleDefinitionId': '/x/roleDefinitions/' + opt('--role'), 'scope': sc, 'condition': opt('--condition'), 'conditionVersion': '2.0'}); save(); sys.exit(1)
    r = {'id': opt('--scope') + '/providers/Microsoft.Authorization/roleAssignments/' + opt('--name'), 'name': opt('--name'),
         'principalId': opt('--assignee-object-id'), 'roleDefinitionId': '/subscriptions/x/providers/Microsoft.Authorization/roleDefinitions/' + opt('--role'),
         'scope': opt('--scope'), 'condition': opt('--condition'), 'conditionVersion': opt('--condition-version'), 'roleDefinitionName': next((r['roleName'] for r in roles if r['name'] == opt('--role')), 'unknown')}
    if fault('reverse-condition'): r['condition'] = r['condition'].replace('DateTimeLessThan', 'DateTimeGreaterThan')
    st.append(r); save()
    if fault('create-lostack'): sys.exit(1)
elif args[:3] == ['role', 'assignment', 'delete'] and 'delete-hang' in faults:
    import time; time.sleep(600)       # 0026 round (Q2): a stalled cleanup delete
elif args[:3] == ['role', 'assignment', 'delete']:
    if fault('delete-fail'): sys.exit(1)
    if 'post-delete-garbage' in faults: open(D + '/deleted-marker', 'w').close()
    for f in faults:
        if f.startswith('arm-after-delete='): open(D + '/after-delete', 'w').write(f.split('=', 1)[1])
    if not fault('delete-noop'):
        st = [r for r in st if r['id'] != opt('--ids')]; save()
elif args[:3] == ['storage', 'container-rm', 'exists']:
    print('true' if os.path.exists(D + '/container.json') else 'false')
elif args[:3] == ['storage', 'container-rm', 'create']:
    if fault('container-public'): pa = 'Blob'
    else: pa = 'None' if opt('--public-access') == 'off' else 'Blob'
    json.dump({'id': '/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/blobServices/default/containers/' + opt('--name'),
               'name': opt('--name'), 'publicAccess': pa}, open(D + '/container.json', 'w')); print('{}')
elif args[:3] == ['storage', 'container-rm', 'show'] and opt('--name') == 'oneclip-pilot':
    # v19 (L-22): the effective containers/read on the pilot container (Owner unless faulted)
    if 'no-owner-read' in faults or 'deny-container-read' in faults: sys.exit(1)
    print(json.dumps({'name': 'oneclip-pilot', 'publicAccess': 'None'}))
elif args[:3] == ['storage', 'container-rm', 'show']:
    if not os.path.exists(D + '/container.json'): sys.exit(3)
    print(open(D + '/container.json').read())
elif args[:2] == ['storage', 'blob']:
    B = D + '/blobs'; os.makedirs(B, exist_ok=True)
    key = opt('--name').replace('/', '%2F'); path = B + '/' + key
    if args[2] == 'exists': print('true' if os.path.exists(path) else 'false')
    elif args[2] == 'upload':
        if fault('upload-fail'): sys.exit(1)
        if os.path.exists(path) and opt('--overwrite') != 'true': sys.exit(4)
        data = open(opt('--file'), 'rb').read()
        if fault('upload-corrupt'): data = data + b'x'
        open(path, 'wb').write(data); open(D + '/uploads', 'a').write(opt('--name') + '\n')
    elif args[2] == 'download':
        if not os.path.exists(path): sys.exit(5)
        open(opt('--file'), 'wb').write(open(path, 'rb').read())
    elif args[2] == 'delete':
        open(D + '/blob-deleted', 'a').write(opt('--name') + '\n'); sys.exit(6)
    else: sys.exit(2)
elif args[:2] == ['account', 'get-access-token']:
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
    t = b({'alg': 'none'}) + '.' + b({'oid': OWNER, 'tid': T}) + '.sig'
    if 'token-empty' in faults: t = ''
    if 'token-other' in faults: t = t[:-3] + 'XYZ'
    if opt('--query') == 'accessToken': print(t)
    else: print(json.dumps({'accessToken': t, 'expiresOn': '2099-01-01 00:00:00.000000', 'expires_on': 4070908800, 'tokenType': 'Bearer', 'tenant': T}))
else:
    print('unexpected az ' + j, file=sys.stderr); sys.exit(2)
