"""Public, stateless API. Keep local workers, shared jobs and paid services private."""
import json

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from channel_lab.backend import app as lab
from channel_lab.backend.react_api import Action, MAX_STEPS
from channel_lab.backend.react_environment import TASK, VERSION, execute

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(lab.UploadBodyLimit)
app.get('/api/health')(lab.health)
app.get('/api/models')(lab.model_info)
app.get('/api/samples')(lab.sample_list)
app.get('/api/samples/{sample_id}')(lab.sample_image)


@app.post('/api/analyze')
async def analyze(file: UploadFile = File(...), mode: str = 'trained'):
    if file.size is None or file.size > 4 * 1024 * 1024:
        raise HTTPException(413, '公网版图片上限为 4 MB')
    result = await lab.analyze(file, mode)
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
