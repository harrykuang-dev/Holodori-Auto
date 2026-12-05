"""Resolve Cooking's packaged ResNet101 point classifier."""

from pathlib import Path

DEFAULT_MODEL = 'resnet101'


def point_model(root):
    file = Path(root) / 'models/inference/point-classifier-resnet101.onnx'
    if not file.is_file():
        raise FileNotFoundError('Missing point model: ' + str(file))
    return file.resolve()
