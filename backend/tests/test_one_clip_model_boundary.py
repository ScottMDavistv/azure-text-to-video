import pytest
from fal_provider import FalQueueClient,validate_model_id
from fal_config import check_fal_configuration
import worker_readiness

MODEL='wan/v2.6/text-to-video'

def test_dotted_model_only_explicit_one_clip(monkeypatch):
    monkeypatch.setenv('FAL_MODEL_ID',MODEL)
    with pytest.raises(ValueError):validate_model_id(MODEL)
    with pytest.raises(ValueError):check_fal_configuration()
    for opt in (False,1,'true',None):
        with pytest.raises(ValueError):FalQueueClient(api_key='offline-fixture',one_clip=opt)
    client=FalQueueClient(model_id=MODEL,api_key='offline-fixture',one_clip=True)
    assert client.model_id==MODEL and client.one_clip is True
    assert validate_model_id('fal-ai/legacy-model')=='fal-ai/legacy-model'


def test_legacy_readiness_not_widened(monkeypatch):
    monkeypatch.setenv('FAL_MODEL_ID',MODEL)
    result=worker_readiness.worker_readiness()
    assert result['checks']['fal_model_configured'] is False
    assert result['checks']['durable_cost_enforcement'] is False
