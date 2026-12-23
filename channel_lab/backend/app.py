"""本地学习网站 API。上传图片只在内存中使用，不落盘，不提供训练入口。"""
import json
import os
import threading
import time
from pathlib import Path
from contextlib import asynccontextmanager

import numpy as np
import torch
from fastapi import FastAPI, HTTPException, File, UploadFile, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from .models import paired_models, node_specs
from .data import ARTIFACTS, ROOT
from .photo_api import (UploadBodyLimit, describe_models, metadata, pack_feature,
                        png_url, read_photo, samples, sample_image)
from .ddpm_api import router as ddpm_router, jobs as ddpm_jobs
from .clip_api import router as clip_router, shutdown as shutdown_clip
from .react_api import router as react_router
from .language_api import router as language_router
from .vision_api import router as vision_router
from .training_api import router as training_router
from .site_auth import SiteAuth

@asynccontextmanager
async def lifespan(app):
    try:
        yield
    finally:
        ddpm_jobs.shutdown()
        await shutdown_clip()


app = FastAPI(title='Channel Lab', version='1.0.0', lifespan=lifespan)
app.include_router(ddpm_router)
app.include_router(clip_router)
app.include_router(react_router)
app.include_router(language_router)
app.include_router(vision_router)
app.include_router(training_router)
app.add_middleware(GZipMiddleware, minimum_size=1000)
torch.set_num_threads(2)
MODELS = paired_models()
RANDOM_MODELS = paired_models()
for model in [*MODELS.values(), *RANDOM_MODELS.values()]:
    model.eval()
LOCK = threading.Lock()
STAMP = None

app.add_middleware(UploadBodyLimit)


def load_models():
    global STAMP
    info = metadata()
    paths = [ARTIFACTS/f'{name}.pt' for name in MODELS]
    if info is None or not all(path.exists() for path in paths):
        return False
    stamp = tuple(path.stat().st_mtime_ns for path in paths)
    if stamp != STAMP:
        states = {}
        for name, path in zip(MODELS, paths):
            checkpoint = torch.load(path, map_location='cpu', weights_only=True)
            if checkpoint['architecture'] != name or checkpoint['split_hash'] != info['split_hash']:
                raise RuntimeError('权重与实验元数据不一致')
            states[name] = checkpoint['state_dict']
        for name, state in states.items():
            MODELS[name].load_state_dict(state)
            MODELS[name].eval()
        STAMP = stamp
    return True


@app.get('/api/health')
def health():
    with LOCK:
        ready = load_models()
    return {'ok': True, 'trained_ready': ready}


@app.get('/api/models')
def model_info():
    with LOCK:
        ready = load_models()
        info = metadata()
    return describe_models(ready, info, {
        name: sum(p.numel() for p in model.parameters()) for name, model in MODELS.items()
    })


app.get('/api/samples')(samples)
app.get('/api/samples/{sample_id}')(sample_image)


@app.post('/api/analyze')
async def analyze(file: UploadFile = File(...), mode: str = Query('trained')):
    image, original_size = await read_photo(file, mode)
    inputs = torch.from_numpy(np.array(image)).permute(2, 0, 1).float().unsqueeze(0)/255
    started = time.perf_counter()
    result = {}
    # 锁保证切换权重和前向互不干扰；前向只在 CPU 执行，小模型无需 GPU。
    with LOCK, torch.inference_mode():
        ready = load_models()
        if mode == 'trained' and not ready:
            raise HTTPException(503, '训练权重尚未就绪，可显式切换到随机权重教学模式')
        models = MODELS if mode == 'trained' else RANDOM_MODELS
        for name, model in models.items():
            logits, features = model(inputs, trace=True)
            specs = node_specs(model, features)
            probabilities = logits.softmax(1)[0].tolist()
            result[name] = {'probabilities': probabilities, 'prediction': int(logits.argmax(1)),
                            'features': {key: {**pack_feature(value.cpu().numpy()), **specs[key]} for key, value in features.items()}}
    return {'mode': mode, 'preprocessed': png_url(image), 'original_size': original_size,
            'input_shape': [1, 3, 64, 64], 'milliseconds': round((time.perf_counter()-started)*1000, 1),
            'models': result}

# 只暴露课程目录中列明的 PDF，禁止把整个论文文件夹作为静态目录。
PAPER_ROOT = Path(os.environ.get('CHANNEL_LAB_PAPER_ROOT', '/Users/Zhuanz/论文')).expanduser().resolve()
PAPER_SOURCES = json.loads(Path(__file__).with_name('paper_sources.json').read_text(encoding='utf-8'))


@app.get('/api/papers/{paper_id}')
def paper_pdf(paper_id: str):
    source = PAPER_SOURCES.get(paper_id)
    if source is None:
        raise HTTPException(404, '课程论文不存在')
    path = (PAPER_ROOT / source['folder'] / source['file']).resolve()
    if not path.is_relative_to(PAPER_ROOT) or not path.is_file():
        raise HTTPException(404, '本地论文未找到，请检查 CHANNEL_LAB_PAPER_ROOT 配置和论文文件夹')
    return FileResponse(path, media_type='application/pdf', filename=source['file'],
                        content_disposition_type='inline')


# 构建完成后单端口提供前端；开发时可使用 Vite 代理。
DIST = ROOT/'frontend'/'dist'
if DIST.exists():
    app.mount('/', StaticFiles(directory=DIST, html=True), name='frontend')

# 最外层：整站访问密码（未设置 CHANNEL_LAB_SITE_PASSWORD 时不启用）。
app.add_middleware(SiteAuth)
