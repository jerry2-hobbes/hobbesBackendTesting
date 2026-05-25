"""Compatibility aliases for the renamed ``voice_pipeline`` package."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys

from voice_pipeline import PhoneConfig, phone_config, router

__all__ = ["router", "phone_config", "PhoneConfig"]


class _VoicePipelineAliasLoader(importlib.abc.Loader):
    """Load ``phone.*`` modules by aliasing them to ``voice_pipeline.*``."""

    def create_module(self, spec):
        target_name = spec.loader_state["target_name"]
        module = importlib.import_module(target_name)
        sys.modules[spec.name] = module
        return module

    def exec_module(self, module) -> None:
        return None


class _VoicePipelineAliasFinder(importlib.abc.MetaPathFinder):
    """Resolve ``phone`` imports to the renamed ``voice_pipeline`` package."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname == __name__:
            return None

        if not fullname.startswith(f"{__name__}."):
            return None

        target_name = f"voice_pipeline{fullname[len(__name__):]}"
        target_spec = importlib.util.find_spec(target_name)
        if target_spec is None:
            return None

        is_package = target_spec.submodule_search_locations is not None
        spec = importlib.util.spec_from_loader(
            fullname,
            _VOICE_PIPELINE_ALIAS_LOADER,
            origin=target_spec.origin,
            is_package=is_package,
        )
        spec.loader_state = {"target_name": target_name}
        if is_package:
            spec.submodule_search_locations = list(target_spec.submodule_search_locations)
        return spec


_VOICE_PIPELINE_ALIAS_LOADER = _VoicePipelineAliasLoader()
_VOICE_PIPELINE_ALIAS_FINDER = _VoicePipelineAliasFinder()

if not any(isinstance(finder, _VoicePipelineAliasFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _VOICE_PIPELINE_ALIAS_FINDER)
