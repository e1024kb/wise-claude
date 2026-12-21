import asyncio

import pytest

from wise_engine.constants import EFFORTS, HARNESSES
from wise_engine.models import (
    catalog_for,
    catalog_model,
    default_effort,
    default_model,
    discover_models,
    merged_catalog,
    parse_model_listing,
)


@pytest.mark.parametrize("harness", HARNESSES)
def test_catalog_defaults_and_lookup(harness):
    catalog = catalog_for(harness)
    assert default_model(harness) == catalog[0]
    assert default_model(harness, "unknown") == catalog[0]
    assert catalog_model(harness, None) is None
    for model in catalog:
        assert catalog_model(harness, " " + model["id"].upper() + " ") == model
        assert default_model(harness, model["id"]) == model
        for wanted in (*EFFORTS, "", "bogus"):
            result = default_effort(model, wanted)
            if not model["efforts"]:
                assert result is None
            elif wanted in model["efforts"]:
                assert result == wanted
            else:
                assert result in model["efforts"]


def test_alias_and_effort_boundaries():
    assert catalog_model("claude", " Opus ")["id"] == "claude-opus-5-5"
    assert catalog_model("codex", "opus") is None
    assert catalog_model("claude", "claude-opus-5")["label"] == "Opus 5"
    assert "claude-opus-5" not in [entry["id"] for entry in merged_catalog("claude")]
    assert catalog_model("claude", " Sonnet ")["id"] == "claude-sonnet-5-6"
    assert catalog_model("claude", "claude-opus-5-6")["label"] == "Opus 5.6"
    for removed in ("claude-opus-4-8", "claude-haiku-4-5", "claude-fable-5"):
        assert catalog_model("claude", removed) is None
    assert catalog_model("claude", "claude-sonnet-5-5")["label"] == "Sonnet 5.5"
    assert "claude-sonnet-5-5" not in [entry["id"] for entry in merged_catalog("claude")]
    assert catalog_model("claude", "claude-sonnet-5")["label"] == "Sonnet 5"
    assert "claude-sonnet-5" not in [entry["id"] for entry in merged_catalog("claude")]
    assert catalog_model("claude", " Haiku ")["id"] == "claude-haiku-5-5"
    assert catalog_model("claude", "claude-fable-5-1")["id"] == "claude-fable-5-1"
    assert "claude-fable-5-1" not in [entry["id"] for entry in merged_catalog("claude")]
    assert [entry["id"] for entry in catalog_for("codex")] == [
        "gpt-6.3-astra",
        "gpt-6.2-sol",
        "gpt-6.1-terra",
        "gpt-6-luna",
    ]
    for typed in [
        "gpt-6.2-astra",
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6-sol",
        "gpt-5.6-sol",
        "gpt-5.6-luna",
        "gpt-5.5",
    ]:
        assert catalog_model("codex", typed)["id"] == typed
        assert typed not in [entry["id"] for entry in merged_catalog("codex")]
    assert default_effort({"efforts": ["medium", "xhigh"]}, "high") == "medium"
    assert default_effort({"efforts": ["medium", "xhigh"]}, "low") == "medium"
    assert default_effort({"efforts": ["medium", "xhigh"]}, "bogus") == "medium"
    assert [entry["id"] for entry in catalog_for("grok")] == [
        "grok-4.7",
        "grok-4.6",
        "composer-2.5",
        "grok-4.5",
    ]
    assert all(
        entry["efforts"] == ["low", "medium", "high", "xhigh"] for entry in catalog_for("grok")
    )
    assert default_effort(catalog_for("grok")[0], "max") == "xhigh"
    assert catalog_model("grok", "grok-4.7-high-fast") is None
    assert catalog_model("grok", "grok-4.6")["id"] == "grok-4.6"
    assert [entry["id"] for entry in catalog_for("claude")] == [
        "claude-fable-5-2",
        "claude-opus-5-5",
        "claude-opus-5-6",
        "claude-sonnet-5-6",
        "claude-haiku-5-5",
    ]


GROK_LISTING = """You are logged in with cursor.com.

Default model: grok-4.7

Available models:
  - default
  * grok-4.7 (default)
  - grok-4.6
  - composer-2.5
  - claude-opus-5-5
  - gpt-6.3-astra
  - bad id!
"""


def test_parse_model_listings():
    grok = parse_model_listing("grok", GROK_LISTING)
    assert [(m["id"], m["label"]) for m in grok] == [
        ("grok-4.7", "grok-4.7"),
        ("grok-4.6", "grok-4.6"),
        ("composer-2.5", "composer-2.5"),
        ("claude-opus-5-5", "claude-opus-5-5"),
        ("gpt-6.3-astra", "gpt-6.3-astra"),
    ]
    assert all(
        m["efforts"] == ["low", "medium", "high", "xhigh"] and "grok" in m["description"]
        for m in grok
    )
    assert parse_model_listing("grok", "Default model: grok-4.7\n") == []
    assert parse_model_listing("claude", GROK_LISTING) == []
    assert parse_model_listing("codex", GROK_LISTING) == []


def test_merged_catalog_keeps_catalog_first_then_reported_unique_additions():
    discovered = parse_model_listing("grok", GROK_LISTING)
    merged = merged_catalog("grok", discovered)
    assert [(m["id"], m["source"]) for m in merged] == [
        ("grok-4.7", "catalog"),
        ("grok-4.6", "catalog"),
        ("composer-2.5", "catalog"),
        ("grok-4.5", "catalog"),
        ("claude-opus-5-5", "harness"),
        ("gpt-6.3-astra", "harness"),
    ]
    # extras keep the harness's own order; a repeated id keeps its first slot
    assert merged == merged_catalog("grok", discovered + list(reversed(discovered)))
    assert [m["source"] for m in merged_catalog("grok")] == ["catalog"] * 4
    shouted = merged_catalog("grok", [{"id": "COMPOSER-2.5"}, {"id": "Kimi-K3"}, {"id": "kimi-k3"}])
    assert [(m["id"], m["source"]) for m in shouted[4:]] == [("Kimi-K3", "harness")]
    assert catalog_model("grok", "gpt-6.3-astra") is None
    assert catalog_model("grok", " GPT-6.3-ASTRA ", discovered)["source"] == "harness"
    assert catalog_model("grok", "composer-2.5", discovered)["source"] == "catalog"
    assert default_model("grok", "gpt-6.3-astra", discovered)["id"] == "gpt-6.3-astra"
    assert default_model("grok", "missing", discovered)["id"] == "grok-4.7"


def test_discover_models_skips_missing_adapters_and_failures():
    class Adapter:
        def __init__(self, rows=None, error=None):
            self.rows, self.error = rows, error

        async def list_models(self):
            if self.error:
                raise self.error
            return self.rows

    class Bare:
        pass

    adapters = {
        "grok": Adapter([dict(id="kimi-k3", label="kimi-k3", description="", efforts=[])]),
        "antigravity": Adapter([]),
        "codex": Adapter(error=OSError("no binary")),
        "claude": Bare(),
    }

    result = asyncio.run(
        discover_models(["grok", "grok", "antigravity", "codex", "claude"], adapters.get)
    )
    assert result == {"grok": adapters["grok"].rows}


def test_claude_argv_expands_wise_aliases():
    from wise_engine.adapters.claude import build_argv

    def model_flag(model):
        argv = build_argv({"mode": "auto", "model": model})
        return argv[argv.index("--model") + 1] if "--model" in argv else None

    assert model_flag("opus") == "claude-opus-5-5"
    assert model_flag(" Sonnet ") == "claude-sonnet-5-6"
    assert model_flag("claude-opus-5-6") == "claude-opus-5-6"
    assert model_flag("inherit") is None
