import sys
from pathlib import Path

# Add SDK paths to sys.path
sys.path.insert(0, '/Users/peter/.cache/gltest-direct/extracted/v0.2.16/py-lib-genlayer-std/11rhn002yfajawsz7fai6mykznbxkxs6l91iskj5cm82c92qhy3v')

# Import and set up WASI mock first
from gltest.direct import wasi_mock
from gltest.direct.vm import VMContext
vm = VMContext()
wasi_mock.set_vm(vm)
sys.modules['_genlayer_wasi'] = wasi_mock

from genlayer import *
import contracts.price_oracle_aggregator as poa

print("Contract class name:", poa.Contract.__name__)
print("Contract class module:", poa.Contract.__module__)
print("Contract class dir:", dir(poa.Contract))
print("Has allow storage:", hasattr(poa.Contract, '__gl_allow_storage__'))
print("Has contract:", hasattr(poa.Contract, '__gl_contract__'))
