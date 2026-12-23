"""Public, stateless API. Keep local workers, shared jobs and paid services private."""
import json
import time

import numpy as np
import onnxruntime as ort

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from channel_lab.backend import photo_api as lab
from channel_lab.backend.data import ARTIFACTS
from channel_lab.backend.react_api import Action, MAX_STEPS
from channel_lab.backend.react_environment import TASK, VERSION, execute

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(lab.UploadBodyLimit)
app.get('/api/samples')(lab.samples)
app.get('/api/samples/{sample_id}')(lab.sample_image)


def load_models():
    info = lab.metadata()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    sessions = {'trained': {}, 'random': {}}
    parameters = {}
    for mode, models in sessions.items():
        for name in ('cnn', 'resnet'):
            path = ARTIFACTS / 'hosted' / f'{name}-{mode}.onnx'
            if not path.is_file():
                continue
            session = ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])
            meta = session.get_modelmeta().custom_metadata_map
            if mode == 'trained' and (not info or meta['split_hash'] != info['split_hash']):
                raise RuntimeError('权重与实验元数据不一致')
            models[name] = session, json.loads(meta['specs'])
            parameters[name] = int(meta['parameters'])
    return sessions, lab.describe_models(len(sessions['trained']) == 2, info, parameters)


MODELS, INFO = load_models()


@app.get('/api/health')
def health():
    return {'ok': True, 'trained_ready': INFO['trained_ready']}


@app.get('/api/models')
def model_info():
    return INFO


@app.post('/api/analyze')
async def analyze(file: UploadFile = File(...), mode: str = 'trained'):
    image, original_size = await lab.read_photo(file, mode, limit=4 * 1024**2)
    if len(MODELS[mode]) != 2:
        raise HTTPException(503, '所选模式的权重尚未就绪')
    inputs = np.asarray(image, dtype=np.float32).transpose(2, 0, 1)[None] / 255
    started = time.perf_counter()
    results = {}
    for name, (session, specs) in MODELS[mode].items():
        probabilities, *features = session.run(['probabilities', *specs], {'image': inputs})
        results[name] = {
            'probabilities': probabilities[0].tolist(),
            'prediction': int(probabilities[0].argmax()),
            'features': {key: {**lab.pack_feature(value), **specs[key]}
                         for key, value in zip(specs, features, strict=True)},
        }
    result = {'mode': mode, 'preprocessed': lab.png_url(image), 'original_size': original_size,
              'input_shape': list(inputs.shape), 'milliseconds': round((time.perf_counter()-started)*1000, 1),
              'models': results}
    # The two full float32 traces exceed the host's buffered response limit.
    data = json.dumps(result, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()

    async def chunks():
        for offset in range(0, len(data), 65536):
            yield data[offset:offset + 65536]

    return StreamingResponse(chunks(), media_type='application/json')


@app.get('/api/experiments/{experiment}/config')
@app.get('/api/experiments/{experiment}/config/{paper_id}')
def config(experiment: str, paper_id: str = ''):
    if experiment not in {'ddpm', 'clip', 'vision', 'language', 'training', 'react'}:
        raise HTTPException(404)
    return {'configured': False, 'problems': ['公网版未启用此模型，实时推理需在自托管版配置'],
            'model_dir': '', 'device': '未启用', 'dtype': '—', 'timeout_seconds': 0,
            'note': '可以继续使用无需权重的教学功能。'}


@app.get('/api/experiments/ddpm/jobs')
def jobs():
    return []


class Investigation(BaseModel):
    fault: bool
    actions: list[Action] = Field(max_length=MAX_STEPS)


@app.post('/api/experiments/react/replay')
def investigate(request: Investigation):
    # Rebuild the exercise from the reader's actions, never from client-supplied
    # observations. Subsequent requests may run on a different instance.
    state = {'fault': request.fault, 'fault_used': False, 'read_ids': set(), 'finished': False}
    events = []
    for step, action in enumerate(request.actions, 1):
        if state['finished']:
            raise HTTPException(422, '调查已结束')
        observation = execute(action.action, action.model_dump(), state)
        events.append({'step': step, 'actor': 'human', 'action': action.model_dump(exclude_defaults=True),
                       'observation': observation})
    return {'task': TASK, 'environment_version': VERSION, 'mode': 'human', 'fault': request.fault,
            'events': events, 'attempts': len(events), 'finished': state['finished'] or len(events) == MAX_STEPS}
