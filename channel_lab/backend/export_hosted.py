"""Export the fixed-size photo classifiers and every teaching tap for ONNX Runtime."""
import json

import onnx
import torch

from .data import ARTIFACTS
from .models import node_specs, paired_models


class TracedClassifier(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, image):
        logits, features = self.model(image, trace=True)
        return (logits.softmax(1), *features.values())


@torch.no_grad()
def export():
    directory = ARTIFACTS / 'hosted'
    directory.mkdir(exist_ok=True)
    split = json.loads((ARTIFACTS / 'metrics.json').read_text())['split_hash']
    image = torch.zeros(1, 3, 64, 64)
    for name, model in paired_models().items():
        model.eval()
        for mode in ('random', 'trained'):
            if mode == 'trained':
                checkpoint = torch.load(ARTIFACTS / f'{name}.pt', map_location='cpu', weights_only=True)
                if checkpoint['architecture'] != name or checkpoint['split_hash'] != split:
                    raise ValueError(f'Invalid checkpoint for {name}')
                model.load_state_dict(checkpoint['state_dict'])
            _, features = model(image, trace=True)
            path = directory / f'{name}-{mode}.onnx'
            torch.onnx.export(TracedClassifier(model).eval(), (image,), path,
                              input_names=['image'], output_names=['probabilities', *features],
                              opset_version=18, dynamo=False)
            graph = onnx.load(path)
            onnx.helper.set_model_props(graph, {
                'specs': json.dumps(node_specs(model, features)),
                'parameters': str(sum(p.numel() for p in model.parameters())),
                'split_hash': split if mode == 'trained' else '',
            })
            onnx.checker.check_model(graph)
            onnx.save(graph, path)


if __name__ == '__main__':
    export()
