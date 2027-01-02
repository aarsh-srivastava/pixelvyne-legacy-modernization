"""Randomised (property-based) testing of the pipeline: a seeded upload generator and its checks.

``generator`` builds valid Oracle uploads (and controlled faults) from a seed, with no database;
``harness`` runs them through the real analysis and pipeline on throwaway PostgreSQL targets and
checks the properties. See docs/randomised-testing.md.
"""
