import importlib.util
from pathlib import Path
import copy
import pytest
spec=importlib.util.spec_from_file_location('alignment',Path(__file__).resolve().parents[2]/'scripts/validate_dev_identity_alignment.py')
gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
BASE={'browser_tenant':'773e9051-c546-4b75-9432-90f4f8242660','server_tenant':'773e9051-c546-4b75-9432-90f4f8242660','spa_client':'6d5e9e96-8be6-445c-9176-3b67d020612c','api_audience':'a5a09b74-aead-455f-9de7-9b844c8a8465','delegated_scope':'api://a5a09b74-aead-455f-9de7-9b844c8a8465/access_as_user','redirect_origin':'http://localhost:5173','browser_origin':'http://127.0.0.1:5173','api_origin':'','allowed_api_origin':'http://127.0.0.1:5173'}
def test_current_dev_and_unconfigured():
    assert gate.validate(BASE)=='ALIGNED_OFFLINE_ONLY'
    assert gate.validate(dict.fromkeys(BASE,''))=='UNCONFIGURED'
@pytest.mark.parametrize('field',list(BASE))
def test_partial_or_misaligned(field):
    bad=copy.deepcopy(BASE);bad[field]='wrong'
    with pytest.raises(ValueError):gate.validate(bad)

def test_actual_cli_normal_and_optimized(tmp_path):
    import json,subprocess,sys
    path=tmp_path/'context.json'
    for mode in ([],['-O']):
        path.write_text(json.dumps(BASE))
        command=[sys.executable,*mode,str(spec.origin),str(path)]
        result=subprocess.run(command,capture_output=True,text=True)
        assert result.returncode==0 and result.stdout=='ALIGNED_OFFLINE_ONLY\n'
        bad=dict(BASE);bad['server_tenant']='SECRET'
        path.write_text(json.dumps(bad))
        result=subprocess.run(command,capture_output=True,text=True)
        assert result.returncode==2 and result.stderr=='BLOCK: identity alignment rejected\n'
