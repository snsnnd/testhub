# -*- coding: utf-8 -*-
"""scptest 通用自动化测试微内核包。"""
from .assertions import default_root_dir, eval_condition, redact_sensitive, redact_text, validate_params
from .context import CancelToken, RunContext
from .contracts import (
    Attachment,
    EntityMeta,
    ImporterPlugin,
    Metric,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
    StepResult,
)
from .engine import GenericEngine
from .expr import check_expr_syntax, safe_eval_expr
from .jobs import JobManager
from .projects import (
    PLUGIN_PACKS,
    annotate_plugins_meta,
    delete_env,
    delete_project,
    find_plan_template_vars,
    list_envs,
    list_project_interfaces,
    list_projects,
    load_env,
    load_project,
    load_project_interface,
    normalize_enabled_plugins,
    plan_used_packs,
    project_dir,
    project_subdir,
    save_env,
    save_project,
)
from .registry import PluginRegistry, get_default_registry
from .storage import LocalFileStorage, StorageBackend

__all__ = [
    "Attachment",
    "CancelToken",
    "EntityMeta",
    "GenericEngine",
    "ImporterPlugin",
    "JobManager",
    "LocalFileStorage",
    "Metric",
    "PLUGIN_PACKS",
    "PluginRegistry",
    "ResourcePlugin",
    "ResultListener",
    "RunContext",
    "StepPlugin",
    "StepResult",
    "StorageBackend",
    "annotate_plugins_meta",
    "check_expr_syntax",
    "default_root_dir",
    "delete_env",
    "delete_project",
    "eval_condition",
    "find_plan_template_vars",
    "get_default_registry",
    "list_envs",
    "list_project_interfaces",
    "list_projects",
    "load_env",
    "load_project",
    "load_project_interface",
    "normalize_enabled_plugins",
    "plan_used_packs",
    "project_dir",
    "project_subdir",
    "redact_sensitive",
    "redact_text",
    "safe_eval_expr",
    "save_env",
    "save_project",
    "validate_params",
]
