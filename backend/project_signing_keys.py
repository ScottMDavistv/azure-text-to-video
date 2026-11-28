"""Bounded single-issuer key cache; no token-selected URL or stale-key fallback."""
import http.client
import json
import threading
import time
from urllib.parse import urlsplit
import jwt

class KeyDependencyError(RuntimeError):
    pass


def fetch_keys(url):
    target = urlsplit(url)
    if target.scheme != 'https' or target.netloc != 'login.microsoftonline.com' or target.query or target.fragment:
        raise KeyDependencyError('Signing key configuration unavailable')
    deadline = time.monotonic() + 5
    connection = http.client.HTTPSConnection(target.hostname, timeout=5)
    try:
        connection.request('GET', target.path, headers={'Accept':'application/json'})
        remaining = deadline - time.monotonic()
        if remaining <= 0: raise KeyDependencyError('Signing key deadline')
        if connection.sock is not None: connection.sock.settimeout(remaining)
        response = connection.getresponse()
        if response.status != 200:
            raise KeyDependencyError('Signing keys unavailable')
        chunks=[]; size=0
        while True:
            remaining=deadline-time.monotonic()
            if remaining <= 0: raise KeyDependencyError('Signing key deadline')
            if connection.sock is not None: connection.sock.settimeout(remaining)
            chunk=response.read1(min(8192,65537-size))
            if not chunk: break
            size+=len(chunk)
            if size>65536: raise KeyDependencyError('Signing key response bound')
            chunks.append(chunk)
        return json.loads(b''.join(chunks))
    except Exception:
        raise KeyDependencyError('Signing keys unavailable') from None
    finally:
        connection.close()


class SigningKeyCache:
    def __init__(self, loader=fetch_keys, clock=time.monotonic):
        self.loader=loader; self.clock=clock; self.lock=threading.Lock()
        self.url=None; self.keys={}; self.expires=0; self.next_refresh=0; self.failed=False

    def get(self,url,kid):
        with self.lock:
            now=self.clock()
            if self.url != url:
                self.url=url; self.keys={}; self.expires=0; self.next_refresh=0; self.failed=False
            if now < self.expires and kid in self.keys:
                return self.keys[kid]
            if now >= self.next_refresh:
                self.next_refresh=now+30
                try:
                    doc=self.loader(url)
                    if type(doc) is not dict or type(doc.get('keys')) is not list or not 1<=len(doc['keys'])<=32:
                        raise ValueError('Key set bound')
                    parsed={}
                    for value in doc['keys']:
                        if not isinstance(value,dict) or value.get('kty')!='RSA' or value.get('use','sig')!='sig':continue
                        key_id=value.get('kid')
                        if type(key_id) is not str or not 1<=len(key_id)<=128 or key_id in parsed:raise ValueError('Key identity')
                        if value.get('alg','RS256')!='RS256':continue
                        key=jwt.PyJWK.from_dict(value,algorithm='RS256').key
                        if key.key_size<2048:raise ValueError('Key strength')
                        parsed[key_id]=key
                    if not parsed:raise ValueError('No signing keys')
                    self.keys=parsed; self.expires=self.clock()+300; self.failed=False
                except Exception:
                    self.failed=True
                    raise KeyDependencyError('Signing keys unavailable') from None
            if self.failed or self.clock() >= self.expires:
                raise KeyDependencyError('Signing keys unavailable')
            if kid not in self.keys:raise jwt.InvalidTokenError('Unknown signing key')
            return self.keys[kid]

CACHE=SigningKeyCache()
