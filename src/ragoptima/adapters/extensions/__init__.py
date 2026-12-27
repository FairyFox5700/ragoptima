"""Optional framework adapters (LangChain, LlamaIndex).

They live behind extras (``pip install 'ragoptima[langchain]'`` / ``'ragoptima[llamaindex]'``) and
are imported lazily: importing this package never imports a framework, and constructing/connecting
an adapter without its extra raises :class:`ExtensionNotAvailableError` with the install command.
"""

from ragoptima.adapters.extensions.base import (
    ExtensionNotAvailableError,
    FrameworkAdapter,
    module_available,
    require_module,
)
from ragoptima.adapters.extensions.langchain import LangChainRAGAdapter
from ragoptima.adapters.extensions.llamaindex import LlamaIndexRAGAdapter

__all__ = [
    "ExtensionNotAvailableError",
    "FrameworkAdapter",
    "LangChainRAGAdapter",
    "LlamaIndexRAGAdapter",
    "module_available",
    "require_module",
]
