"""Modules built on the Chief of Staff 2.0 engine.

A module owns its own tables, links to tasks through cos_link or its own task_id column, reacts to
events, keeps its permission rules in app/engine/policy.py, and never imports another module.
Each module exposes `router` (mounted under /api/v2 by app/api/v2/__init__.py).
"""
