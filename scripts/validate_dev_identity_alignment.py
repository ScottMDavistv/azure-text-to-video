"""Offline deployment-input alignment; does not restrict authenticated app callers."""
import json
import sys
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

def guid(value):
    if type(value) is not str or str(UUID(value))!=value:raise ValueError('Canonical GUID required')
    return value

def origin(value):
    p=urlsplit(value)
    if p.username or p.password or p.query or p.fragment or p.path not in ('','/') or not p.hostname:raise ValueError('Origin required')
    if p.scheme!='https' and not (p.scheme=='http' and p.hostname in ('localhost','127.0.0.1')):raise ValueError('Secure origin required')
    return value.rstrip('/')

def validate(config):
    fields={'browser_tenant','server_tenant','spa_client','api_audience','delegated_scope','redirect_origin','browser_origin','api_origin','allowed_api_origin'}
    if type(config) is not dict or set(config)!=fields:raise ValueError('Exact configuration required')
    if all(v=='' for v in config.values()):return 'UNCONFIGURED'
    tenant=guid(config['browser_tenant'])
    if tenant!=guid(config['server_tenant']):raise ValueError('Tenant mismatch')
    spa=guid(config['spa_client']);api=guid(config['api_audience'])
    browser=(Path(__file__).resolve().parents[1]/'frontend/src/entraAuth.ts').read_text()
    for key,value in [('tenantId',tenant),('apiClientId',api)]:
        matches=re.findall(r"const "+key+r" = '([^']+)'",browser)
        if matches != [value]:raise ValueError('Browser build configuration mismatch')
    if spa==api:raise ValueError('Distinct SPA/API applications required')
    if config['delegated_scope']!=f'api://{api}/access_as_user':raise ValueError('Scope mismatch')
    if config['browser_origin'] not in ('http://localhost:5173','http://127.0.0.1:5173'):
        raise ValueError('Current browser only supports registered local development origins')
    if origin(config['api_origin'] or config['browser_origin']) != origin(config['browser_origin']):
        raise ValueError('Current dev flow requires same-origin API proxy; cross-origin policy unverified')
    if origin(config['redirect_origin'])!=origin(config['browser_origin']).replace('http://127.0.0.1:5173','http://localhost:5173'):raise ValueError('Redirect mismatch')
    if origin(config['api_origin'] or config['browser_origin'])!=origin(config['allowed_api_origin']):raise ValueError('API origin mismatch')
    return 'ALIGNED_OFFLINE_ONLY'

def main(argv=None):
    try:
        args=sys.argv[1:] if argv is None else argv
        if len(args)!=1:raise ValueError('One config required')
        with open(args[0]) as source: result=validate(json.load(source))
        print(result);return 0
    except Exception:
        print('BLOCK: identity alignment rejected',file=sys.stderr);return 2

if __name__=='__main__':raise SystemExit(main())
