import json
from concurrent.futures import ThreadPoolExecutor
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from project_signing_keys import SigningKeyCache,KeyDependencyError
from test_project_api_security import configured,claims,signed_token
import project_oidc

def jwk(key,kid):
    return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),'kid':kid,'use':'sig','alg':'RS256'}

@pytest.fixture
def key():return rsa.generate_private_key(public_exponent=65537,key_size=2048)

def test_cache_concurrent_unknown_cooldown_rotation_expiry(key):
    now=[100.];calls=[];doc={'keys':[jwk(key,'old')]}
    def load(url):calls.append(url);return doc
    cache=SigningKeyCache(load,lambda:now[0])
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert len(list(pool.map(lambda _:cache.get('configured','old'),range(20))))==20
    for i in range(100):
        with pytest.raises(jwt.InvalidTokenError):cache.get('configured',str(i))
    assert calls==['configured']
    now[0]+=31;doc={'keys':[jwk(key,'new')]}
    assert cache.get('configured','new')
    with pytest.raises(jwt.InvalidTokenError):cache.get('configured','old')
    now[0]+=301
    def fail(_):raise RuntimeError('SECRET')
    cache.loader=fail
    for _ in range(5):
        with pytest.raises(KeyDependencyError,match='Signing keys unavailable'):cache.get('configured','new')
    assert len(cache.keys)==1

@pytest.mark.parametrize('doc',[{}, {'keys':[]},{'keys':[{}]*33}, {'keys':[{'kty':'RSA','kid':'a'}]}])
def test_invalid_keysets_fail_closed(doc):
    cache=SigningKeyCache(lambda _:doc)
    with pytest.raises(KeyDependencyError):cache.get('configured','a')

def test_malformed_header_never_fetches(configured,monkeypatch):
    calls=[];monkeypatch.setattr(project_oidc.CACHE,'get',lambda *a:calls.append(a))
    for token in ['bad',jwt.encode(claims(),'synthetic-fixture-secret-at-least-32-characters',algorithm='HS256',headers={'kid':'bad'}),'x'*8193]:
        with pytest.raises(project_oidc.ProjectIdentityError):project_oidc.verify_entra_access_claims(token)
    assert calls==[]

def test_key_dependency_not_invalid_identity(configured,key,monkeypatch):
    def fail(*args):raise KeyDependencyError('Signing keys unavailable')
    monkeypatch.setattr(project_oidc.CACHE,'get',fail)
    with pytest.raises(KeyDependencyError):project_oidc.verify_entra_access_claims(signed_token(key,claims()))

@pytest.mark.parametrize('status,size',[ (302,0),(200,65537) ])
def test_transport_redirect_and_size_refused(monkeypatch,status,size):
    import project_signing_keys as module
    from unittest.mock import Mock
    connection=Mock();response=Mock();response.status=status
    response.read1.side_effect=[b'x'*size,b'']
    connection.getresponse.return_value=response
    monkeypatch.setattr(module.http.client,'HTTPSConnection',lambda host,timeout:connection)
    with pytest.raises(KeyDependencyError):module.fetch_keys('https://login.microsoftonline.com/configured/keys')
    connection.close.assert_called_once()
    assert connection.request.call_count==1


def test_transport_deadline_and_host_rejected(monkeypatch):
    import project_signing_keys as module
    from unittest.mock import Mock
    connection=Mock();factory=Mock(return_value=connection)
    monkeypatch.setattr(module.http.client,'HTTPSConnection',factory)
    with pytest.raises(KeyDependencyError):module.fetch_keys('https://foreign.invalid/keys')
    factory.assert_not_called()
    times=iter([0,6]);monkeypatch.setattr(module.time,'monotonic',lambda:next(times))
    with pytest.raises(KeyDependencyError):module.fetch_keys('https://login.microsoftonline.com/configured/keys')
    connection.getresponse.assert_not_called()
