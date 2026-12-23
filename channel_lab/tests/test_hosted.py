import base64

import numpy as np
import pytest
from fastapi.testclient import TestClient

pytest.importorskip('onnxruntime', reason='Hosted tests require the root requirements.txt')
from api.lab import app


@pytest.mark.parametrize('mode', ['trained', 'random'])
def test_export_matches_pytorch(mode):
    pytest.importorskip('torch')
    from channel_lab.backend.app import app as original

    with TestClient(app) as hosted, TestClient(original) as local:
        assert hosted.get('/api/models').json() == local.get('/api/models').json()
        for sample in hosted.get('/api/samples').json():
            image = hosted.get(sample['url']).content
            path = f'/api/analyze?mode={mode}'
            expected = local.post(path, files={'file': image}).json()['models']
            actual = hosted.post(path, files={'file': image}).json()['models']
            for name, reference in expected.items():
                model = actual[name]
                assert model['prediction'] == reference['prediction']
                np.testing.assert_allclose(model['probabilities'], reference['probabilities'], atol=1e-5)
                assert model['features'].keys() == reference['features'].keys()
                for key, feature in reference['features'].items():
                    output = model['features'][key]
                    for field in ('shape', 'input_shape', 'parameters', 'operation', 'kernel', 'stride'):
                        assert output[field] == feature[field]
                    np.testing.assert_allclose(
                        np.frombuffer(base64.b64decode(output['data']), dtype='<f4'),
                        np.frombuffer(base64.b64decode(feature['data']), dtype='<f4'),
                        atol=1e-4, rtol=1e-5, err_msg=f'{name}/{key}')


def test_hosted_sample_and_upload():
    with TestClient(app) as client:
        assert client.get('/api/health').json()['trained_ready']
        samples = client.get('/api/samples').json()
        assert len(samples) == 2
        photo = client.get(samples[0]['url'])
        response = client.post('/api/analyze?mode=trained', files={'file': photo.content})
        assert response.status_code == 200
        assert set(response.json()['models']) == {'cnn', 'resnet'}
        assert 'content-length' not in response.headers
        assert client.post('/api/analyze', files={'file': b'x' * (4 * 1024**2 + 1)}).status_code == 413


def test_hosted_workers_are_not_exposed():
    with TestClient(app) as client:
        for path in ('clip/config', 'language/config/06', 'training/config/14',
                     'vision/config/10', 'react/config', 'ddpm/config'):
            assert client.get('/api/experiments/' + path).json()['configured'] is False
        assert client.get('/api/experiments/ddpm/jobs').json() == []
        for path in ('react/sessions', 'ddpm/jobs', 'language/run', 'clip/compare'):
            assert client.post('/api/experiments/' + path).status_code in (404, 405)


def test_hosted_reader_recomputes_observations_without_shared_state():
    path = '/api/experiments/react/replay'
    actions = [{'action': 'read', 'document_id': doc} for doc in ['E-01', 'E-01', 'A-07']]
    actions.append({'action': 'finish', 'answer': '海岚市', 'sources': ['E-01', 'A-07']})
    with TestClient(app) as client:
        result = client.post(path, json={'fault': True, 'actions': actions}).json()
        assert result['events'][0]['observation']['retryable']
        assert result['events'][-1]['observation']['success']
        other = client.post(path, json={'fault': False, 'actions': actions[-1:]}).json()
        assert not other['events'][0]['observation']['success']
        assert client.post(path, json={'fault': False, 'actions': actions[:1] * 9}).status_code == 422
