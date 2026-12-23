"""Shared photo API: no framework-specific model imports."""
import base64
import io
import json
import warnings

from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.formparsers import MultiPartParser

from .data import ARTIFACTS, DATA, preprocess, read_records

MAX_BYTES = 10 * 1024 * 1024
# 有效上传留在内存中，不触发 Starlette 默认 1 MB 的临时文件落盘。
MultiPartParser.spool_max_size = MAX_BYTES + 65536
Image.MAX_IMAGE_PIXELS = 20_000_000


class UploadBodyLimit:
    """在 multipart 解析之前限制整个请求体，包括未声明 Content-Length 的请求。"""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        limits = {'/api/analyze': MAX_BYTES + 65536, '/api/experiments/clip/compare': 3_000_000}
        path = scope.get('path', '')
        limit = limits.get(path)
        if path == '/api/experiments/vision/run':
            limit = 6_600_000
        if path.startswith('/api/experiments/react/') or path.startswith('/api/experiments/language/') or path.startswith('/api/experiments/training/'):
            limit = 16384
        if scope['type'] != 'http' or limit is None or scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            body.extend(message.get('body', b''))
            if len(body) > limit:
                return await JSONResponse({'detail': f'请求体超过 {limit} 字节限制'}, status_code=413)(scope, receive, send)
            if not message.get('more_body', False):
                break
        sent = False
        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
            return await receive()
        await self.app(scope, replay, send)


def metadata():
    path = ARTIFACTS/'metrics.json'
    if not path.exists():
        return None
    result = json.loads(path.read_text())
    if set(result.get('models', {})) != {'cnn', 'resnet'}:
        return None
    return result


def describe_models(ready, info, parameters):
    return {'trained_ready': ready, 'experiment': info,
            'models': {name: {'parameters': count,
                              'name': '普通 CNN' if name == 'cnn' else '小型 ResNet'}
                       for name, count in parameters.items()},
            'input_size': 64, 'classes': ['猫', '狗']}


def samples():
    try:
        records = read_records('test')
    except FileNotFoundError:
        return []
    result = []
    for label in (0, 1):
        name = next(name for name, species in records if species == label)
        result.append({'id': name, 'label': label, 'name': '猫咪样本' if label == 0 else '狗狗样本',
                       'url': f'/api/samples/{name}', 'source': 'Oxford-IIIT Pet · 官方测试集'})
    return result


def sample_image(sample_id: str):
    if sample_id not in {s['id'] for s in samples()}:
        raise HTTPException(404, '样本不存在')
    return FileResponse(DATA/'images'/f'{sample_id}.jpg', media_type='image/jpeg')


def png_url(image):
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode()


def pack_feature(tensor):
    array = tensor[0].astype('<f4')
    flat = array.reshape(array.shape[0], -1)
    return {'shape': list(tensor.shape), 'data': base64.b64encode(array.tobytes()).decode(),
            'min': float(array.min()), 'max': float(array.max()), 'mean': float(array.mean()),
            'channels': [{'min': float(a.min()), 'max': float(a.max()), 'mean': float(a.mean())} for a in flat]}


async def read_photo(file, mode, limit=MAX_BYTES):
    if mode not in ('trained', 'random'):
        raise HTTPException(400, '未知权重模式')
    content = await file.read(limit+1)
    await file.close()
    if len(content) > limit:
        raise HTTPException(413, f'图片超过 {limit // 1024**2} MB，请缩小后重试')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as source:
                if source.format not in ('JPEG', 'PNG', 'WEBP'):
                    raise ValueError('unsupported format')
                original_size = list(ImageOps.exif_transpose(source).size)
                image = preprocess(source)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(400, '无法读取图片，请上传有效的 JPG、PNG 或 WebP（最多 2000 万像素）')
    return image, original_size
