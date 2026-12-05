"""DirectML adapter selection for Cooking."""

import os
from holodori.gpu_adapters import adapter_inventory


def enumerate_adapters():
    if os.name != 'nt':
        return []
    return [
        {'device': adapter['device_id'], 'gpu': adapter['name'],
         'vendor_id': adapter['vendor_id'], 'dedicated_video_bytes': adapter['dedicated_bytes'],
         'api': 'DirectX 12'}
        for adapter in adapter_inventory(strict=False)
        if adapter['eligible']
    ]


def directml_adapter():
    adapters=enumerate_adapters()
    requested=os.environ.get('COOKING_DML_DEVICE')
    if requested is not None:
        selected=next((a for a in adapters if a['device']==int(requested)),None)
        if selected is None:raise RuntimeError('Requested DirectML GPU unavailable')
        return selected
    if not adapters:raise RuntimeError('No hardware DirectX 12 GPU available')
    return max(adapters,key=lambda a:a['dedicated_video_bytes'])
