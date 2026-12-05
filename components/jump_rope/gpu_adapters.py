"""DirectML adapter selection for Jump Rope."""

from holodori.gpu_adapters import adapter_inventory

def hardware_adapters():
    # Same explicit device selection as before; inventory includes excluded
    # adapters so a report explains why a visible GPU was not selected.
    return sorted((a for a in adapter_inventory() if a['eligible']),
                  key=lambda a:(-a['dedicated_bytes'],a['device_id']))
