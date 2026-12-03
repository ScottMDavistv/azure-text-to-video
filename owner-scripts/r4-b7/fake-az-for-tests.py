#!/usr/bin/python3
import json, sys, os, base64
args = sys.argv[1:]; D = '/tmp/b7w'; S = D + '/state.json'; R = D + '/roles.json'; F = D + '/faults'
st = json.load(open(S)) if os.path.exists(S) else []
roles = json.load(open(R)) if os.path.exists(R) else []
faults = open(F).read().split() if os.path.exists(F) else []
open(D + '/calls', 'a').write(' '.join(args) + '\n')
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
    rows = [r for r in roles if r['roleName'] == opt('--name')]
    if '--query' in args: print(len(rows))
    else: print(json.dumps(rows))
elif args[:3] == ['role', 'definition', 'create']:
    d = json.load(open(opt('--role-definition')[1:]))
    name = '11111111-aaaa-4bbb-8ccc-000000000001'
    if fault('define-wrong'): d['DataActions'] = d['DataActions'] + ['Microsoft.Storage/storageAccounts/blobServices/containers/blobs/delete']
    roles.append({'name': name, 'roleName': d['Name'], 'roleType': 'CustomRole', 'assignableScopes': d['AssignableScopes'],
                  'permissions': [{'actions': d['Actions'], 'notActions': d['NotActions'], 'dataActions': d['DataActions'], 'notDataActions': d['NotDataActions']}]})
    save()
elif args[:3] == ['role', 'assignment', 'list']:
    if fault('list-fail'): sys.exit(1)
    sc = opt('--scope')
    if '--all' in args: rows = st
    elif '--include-inherited' in args: rows = [r for r in st if r['scope'] == sc or sc.startswith(r['scope'] + '/')]
    else: rows = [r for r in st if r['scope'] == sc]
    print(json.dumps(rows))
elif args[:3] == ['role', 'assignment', 'create']:
    if fault('create-fail'): sys.exit(1)
    if fault('create-fail-other'):
        sc=opt('--scope'); st.append({'id': sc + '/providers/Microsoft.Authorization/roleAssignments/other', 'name': 'other', 'principalId': opt('--assignee-object-id'),
            'roleDefinitionId': '/x/roleDefinitions/' + opt('--role'), 'scope': sc, 'condition': opt('--condition'), 'conditionVersion': '2.0'}); save(); sys.exit(1)
    r = {'id': opt('--scope') + '/providers/Microsoft.Authorization/roleAssignments/' + opt('--name'), 'name': opt('--name'),
         'principalId': opt('--assignee-object-id'), 'roleDefinitionId': '/subscriptions/x/providers/Microsoft.Authorization/roleDefinitions/' + opt('--role'),
         'scope': opt('--scope'), 'condition': opt('--condition'), 'conditionVersion': opt('--condition-version'), 'roleDefinitionName': 'R4 B7 pilot blob writer'}
    if fault('reverse-condition'): r['condition'] = r['condition'].replace('DateTimeLessThan', 'DateTimeGreaterThan')
    st.append(r); save()
    if fault('create-lostack'): sys.exit(1)
elif args[:3] == ['role', 'assignment', 'delete']:
    if fault('delete-fail'): sys.exit(1)
    if 'post-delete-garbage' in faults: open(D + '/deleted-marker', 'w').close()
    if not fault('delete-noop'):
        st = [r for r in st if r['id'] != opt('--ids')]; save()
elif args[:1] == ['rest']:
    url = opt('--url'); i = url.split('https://management.azure.com', 1)[1].split('?')[0]
    if fault('get-unknown'): print('ERROR: (InternalServerError) transient', file=sys.stderr); sys.exit(1)
    if fault('get-garbage') or os.path.exists(D + '/deleted-marker'): print('{"id": "%s", "properties": {}}' % i); sys.exit(0)
    rows = [r for r in st if r['id'].lower() == i.lower()]
    if fault('get-fake-notfound'):
        print('ERROR: Bad Request({"error":{"code":"InvalidRequest","message":"see RoleAssignmentNotFound docs"}})', file=sys.stderr); sys.exit(1)
    if fault('get-fake-notfound-nested'):
        print('ERROR: Not Found({"error":{"code":"ResourceNotFound","details":[{"code":"RoleAssignmentNotFound"}]}})', file=sys.stderr); sys.exit(1)
    if fault('get-absent-once') or not rows:
        if os.path.exists(D + '/warn'): print('WARNING: You have 2 update(s) available.', file=sys.stderr)
        print('ERROR: Not Found({"error":{"code":"RoleAssignmentNotFound","message":"The role assignment \'%s\' is not found."}})' % i.rsplit('/',1)[-1], file=sys.stderr); sys.exit(1)
    r = rows[0]
    print(json.dumps({'id': r['id'], 'name': r['name'], 'type': 'Microsoft.Authorization/roleAssignments',
                      'properties': {k: r.get(k) for k in ('principalId', 'roleDefinitionId', 'scope', 'condition', 'conditionVersion')}}))
elif args[:2] == ['account', 'get-access-token']:
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
    t = b({'alg': 'none'}) + '.' + b({'oid': OWNER, 'tid': T}) + '.sig'
    print(json.dumps({'accessToken': t, 'expiresOn': '2099-01-01 00:00:00.000000', 'expires_on': 4070908800, 'tokenType': 'Bearer', 'tenant': T}))
else:
    print('unexpected az ' + j, file=sys.stderr); sys.exit(2)
