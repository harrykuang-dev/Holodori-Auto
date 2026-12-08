from holodori.gpu_adapters import adapter_inventory

def hardware_adapters():
    return sorted((a for a in adapter_inventory() if a['eligible']),
                  key=lambda a:(-a['dedicated_bytes'],a['device_id']))
