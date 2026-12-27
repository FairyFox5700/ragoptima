"""Phase 2: adapter registry and optional LangChain / LlamaIndex extension adapters."""

from __future__ import annotations

import sys

import pytest

from ragoptima.adapters.base import AdapterError, UnsupportedParameterError
from ragoptima.adapters.extensions import (
    ExtensionNotAvailableError,
    LangChainRAGAdapter,
    LlamaIndexRAGAdapter,
    module_available,
)
from ragoptima.adapters.registry import (
    AdapterRegistry,
    AdapterTypeInfo,
    BuildContext,
    ExtensionFactory,
    UnknownAdapterType,
    default_adapter_registry,
)
from ragoptima.connectors.ssrf import EgressPolicy
from tests.test_blackbox_adapter import ENV, ok_handler, spec_dict

# --- registry ---------------------------------------------------------------------------


def test_registry_lists_native_and_optional_types():
    reg = default_adapter_registry()
    keys = {t.key: t for t in reg.list()}
    assert set(keys) == {"synthetic", "blackbox_http", "langchain", "llamaindex"}
    assert keys["synthetic"].native and not keys["synthetic"].configurable_via_api
    assert keys["blackbox_http"].native and keys["blackbox_http"].configurable_via_api
    assert keys["langchain"].extra == "langchain" and not keys["langchain"].native


def test_registry_rejects_duplicates_and_unknown_types():
    reg = default_adapter_registry()
    with pytest.raises(ValueError, match="already registered"):
        reg.register(AdapterTypeInfo(key="synthetic", display_name="x", description="",
                                     native=True, configurable_via_api=False), lambda c, x: None)
    with pytest.raises(UnknownAdapterType):
        reg.build("nope", {}, BuildContext())
    with pytest.raises(UnknownAdapterType):
        reg.get("nope")


def test_custom_adapter_types_can_be_registered():
    reg = AdapterRegistry()
    reg.register(AdapterTypeInfo(key="mine", display_name="Mine", description="d", native=False,
                                 configurable_via_api=False), lambda c, x: "built")  # type: ignore[arg-type,return-value]
    assert reg.build("mine", {}, BuildContext()) == "built"


def test_registry_builds_synthetic_and_blackbox(local_server):
    from ragoptima.synthetic.corpus import build_world

    reg = default_adapter_registry()
    synth = reg.build("synthetic", {}, BuildContext(world=build_world(seed=7)))
    assert synth.get_capabilities().simulated
    with pytest.raises(AdapterError, match="needs the demo world"):
        reg.build("synthetic", {}, BuildContext())
    local_server.handler = ok_handler
    ctx = BuildContext(policy=EgressPolicy(allow_private_networks=True, allow_insecure_http=True),
                       secrets=ENV)
    bb = reg.build("blackbox_http", spec_dict(local_server.url), ctx)
    bb.connect()
    assert bb.execute_query("q").answer
    with pytest.raises(Exception, match="extra_forbidden|Extra inputs"):
        reg.build("blackbox_http", {**spec_dict(local_server.url), "script": "x"}, ctx)


# --- optional extras fail clearly ---------------------------------------------------------


def test_langchain_adapter_fails_clearly_when_extra_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "langchain_core", None)
    ad = LangChainRAGAdapter(lambda cfg: object(), ["top_k"])
    with pytest.raises(ExtensionNotAvailableError, match=r"pip install 'ragoptima\[langchain\]'"):
        ad.connect()
    assert not module_available("langchain_core")
    assert ad.health_check().healthy is False and "ragoptima[langchain]" in ad.health_check().detail
    info = {t.key: t for t in default_adapter_registry().list()}["langchain"]
    assert info.available is False and "ragoptima[langchain]" in (info.unavailable_reason or "")


def test_llamaindex_adapter_fails_clearly_when_extra_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_index.core", None)
    ad = LlamaIndexRAGAdapter(lambda cfg: object(), ["top_k"])
    with pytest.raises(ExtensionNotAvailableError, match=r"ragoptima\[llamaindex\]"):
        ad.connect()


def test_registry_build_without_extra_fails_before_factory_lookup(monkeypatch):
    monkeypatch.setitem(sys.modules, "langchain_core", None)
    with pytest.raises(ExtensionNotAvailableError):
        default_adapter_registry().build(
            "langchain", {"kind": "langchain", "factory": "x"}, BuildContext())


def test_importing_adapters_package_does_not_import_frameworks():
    import subprocess

    code = ("import sys, ragoptima.adapters.registry; "
            "bad=[m for m in sys.modules if m.split('.')[0] in ('langchain_core','llama_index')]; "
            "print(bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={"PYTHONPATH": "src", "PATH": ""}, check=True)
    assert out.stdout.strip() == "[]"


# --- LangChain (real langchain-core when installed) ----------------------------------------


def test_langchain_adapter_with_real_runnable():
    pytest.importorskip("langchain_core")
    from langchain_core.documents import Document
    from langchain_core.runnables import RunnableLambda

    seen = []

    def factory(cfg):
        k = cfg["top_k"]

        def run(inp):
            seen.append((inp["input"], k))
            docs = [Document(page_content=f"text {i}", metadata={"doc_id": f"d{i}", "score": 1 / (i + 1)})
                    for i in range(k)]
            return {"answer": f"answer with k={k}", "context": docs}

        return RunnableLambda(run)

    ad = LangChainRAGAdapter(factory, ["top_k", "chunk_size", "chunk_overlap"])
    ad.connect()
    r = ad.execute_query("hello")
    assert r.answer == "answer with k=5" and len(r.retrieved_documents) == 5
    assert r.retrieved_documents[0].doc_id == "d0" and r.retrieved_documents[1].score == 0.5
    assert r.metadata["latency_source"] == "client_measured" and r.metadata["token_usage_reported"] is False
    res = ad.apply_configuration({"top_k": 2, "chunk_size": 400})
    assert res.requires_reindex is True
    assert len(ad.execute_query("again").retrieved_documents) == 2
    assert seen[-1] == ("again", 2)
    ad.reset_configuration()
    assert ad.get_configuration()["top_k"] == 5
    assert len(ad.execute_query("third").retrieved_documents) == 5


def test_langchain_adapter_declares_capabilities_and_refuses_unsupported():
    pytest.importorskip("langchain_core")
    ad = LangChainRAGAdapter(lambda cfg: None, ["top_k"])
    caps = ad.get_capabilities()
    assert caps.supported_parameters == ["top_k"]
    assert "temperature" in caps.unsupported_parameters and "parent_chunk_size" in caps.unsupported_parameters
    with pytest.raises(UnsupportedParameterError, match="temperature"):
        ad.apply_configuration({"temperature": 0.5})
    assert not ad.validate_configuration({"temperature": 0.5}).valid


def test_langchain_message_and_string_outputs():
    pytest.importorskip("langchain_core")
    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    msg = AIMessage(content="from a model", usage_metadata={"input_tokens": 10, "output_tokens": 3,
                                                           "total_tokens": 13})
    ad = LangChainRAGAdapter(lambda cfg: RunnableLambda(lambda x: msg), ["top_k"])
    ad.connect()
    r = ad.execute_query("q")
    assert r.answer == "from a model" and (r.token_usage.input, r.token_usage.output) == (10, 3)
    assert r.metadata["token_usage_reported"] is True
    ad2 = LangChainRAGAdapter(lambda cfg: RunnableLambda(lambda x: "plain"), ["top_k"])
    ad2.connect()
    assert ad2.execute_query("q").answer == "plain"


def test_langchain_errors_are_wrapped_and_bad_output_detected():
    pytest.importorskip("langchain_core")
    from langchain_core.runnables import RunnableLambda

    def boom(x):
        raise RuntimeError("model offline")

    ad = LangChainRAGAdapter(lambda cfg: RunnableLambda(boom), ["top_k"])
    ad.connect()
    with pytest.raises(AdapterError, match="RuntimeError: model offline"):
        ad.execute_query("q")
    ad2 = LangChainRAGAdapter(lambda cfg: RunnableLambda(lambda x: {"weird": 1}), ["top_k"])
    ad2.connect()
    with pytest.raises(AdapterError, match="none of the answer keys"):
        ad2.execute_query("q")


def test_adapter_requires_connect_before_query():
    pytest.importorskip("langchain_core")
    with pytest.raises(AdapterError, match="not connected"):
        LangChainRAGAdapter(lambda cfg: None, ["top_k"]).execute_query("q")


# --- LlamaIndex (real llama-index-core when installed) --------------------------------------


def test_llamaindex_adapter_with_real_response_objects():
    pytest.importorskip("llama_index.core")
    from llama_index.core.base.response.schema import Response
    from llama_index.core.schema import NodeWithScore, TextNode

    class Engine:
        def __init__(self, k):
            self.k = k

        def query(self, q):
            nodes = [NodeWithScore(node=TextNode(text=f"chunk {i}", id_=f"n{i}",
                                                 metadata={"file_name": f"f{i}.pdf"}), score=0.9 - i / 10)
                     for i in range(self.k)]
            return Response(response=f"ans({q})", source_nodes=nodes)

    ad = LlamaIndexRAGAdapter(lambda cfg: Engine(cfg["top_k"]), ["top_k"])
    ad.connect()
    r = ad.execute_query("hi")
    assert r.answer == "ans(hi)"
    assert [(d.doc_id, d.chunk_id) for d in r.retrieved_documents][:2] == [("f0.pdf", "n0"), ("f1.pdf", "n1")]
    assert r.retrieved_documents[0].score == pytest.approx(0.9)
    ad.apply_configuration({"top_k": 2})
    assert len(ad.execute_query("hi").retrieved_documents) == 2


# --- registry-built extension adapters ---------------------------------------------------


def test_registry_builds_extension_adapter_from_operator_registered_factory():
    pytest.importorskip("langchain_core")
    from langchain_core.runnables import RunnableLambda

    fac = ExtensionFactory(name="legal-chain", build=lambda cfg: RunnableLambda(lambda x: "ok"),
                           parameters=["top_k", "temperature"], baseline={"top_k": 4})
    ctx = BuildContext(extension_factories={"legal-chain": fac})
    reg = default_adapter_registry()
    ad = reg.build("langchain", {"kind": "langchain", "factory": "legal-chain",
                                 "parameters": ["top_k"]}, ctx)
    assert ad.get_capabilities().supported_parameters == ["top_k"]
    assert ad.get_configuration()["top_k"] == 4
    ad.connect()
    assert ad.execute_query("q").answer == "ok"
    listing = {t.key: t for t in reg.list(ctx)}["langchain"]
    assert listing.available and listing.registered_factories == ["legal-chain"]


def test_registry_extension_rejects_unregistered_factory_and_undeclared_parameters():
    pytest.importorskip("langchain_core")
    fac = ExtensionFactory(name="f", build=lambda cfg: None, parameters=["top_k"])
    ctx = BuildContext(extension_factories={"f": fac})
    reg = default_adapter_registry()
    with pytest.raises(AdapterError, match="cannot be supplied through the API"):
        reg.build("langchain", {"kind": "langchain", "factory": "os.system"}, ctx)
    with pytest.raises(AdapterError, match="does not declare parameters"):
        reg.build("langchain", {"kind": "langchain", "factory": "f", "parameters": ["temperature"]}, ctx)
    with pytest.raises(Exception, match="Extra inputs"):
        reg.build("langchain", {"kind": "langchain", "factory": "f", "code": "x"}, ctx)
