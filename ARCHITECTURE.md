# Architecture

The module is described in [docs/architecture-20.md](docs/architecture-20.md):
one module, Pydantic AI inside Odoo, on Odoo 19 and 20. The plan and the
spikes behind it are in [docs/plans/](docs/plans/).

The 1.6.x module (Claude as a provider for Odoo 19 Enterprise's `ai` app)
is retired. Its code and its architecture document live on the
[`19.0-legacy`](https://github.com/pantalytics/pan_ai_pro/tree/19.0-legacy)
branch, kept for the installs that have not upgraded yet.

## Upgrades run next to live crons

CloudPepper runs `-u` while the old service and its crons keep running, and
crons cannot be paused (confirmed by CloudPepper, 30-11-2026). Odoo upgrades in
repeatable read, so a cron writing the same rows makes PostgreSQL abort the
upgrade. The host restarts on the new code anyway, over the old schema:
`column ... does not exist` on every request (Juffermans prod, 26-11-2026).

- Bump `version` in `__manifest__.py` on every change to a module. Without a
  higher version no host runs `-u`.
- New stored field with a default on a table a cron writes: create the column
  in a pre-migrate, `ALTER TABLE t ADD COLUMN IF NOT EXISTS c <type> DEFAULT <value>`.
  PostgreSQL does that without touching rows, and Odoo then skips its own fill.
- Rewriting rows of such a table (data migration, rename, new stored compute):
  deactivate the cron first, release, check the installed version, reactivate.
- Keep per-run cron state (last run, cursors) in its own table, not on the
  business table. Make crons idempotent: jobs that came due during the restart
  run once afterwards.
- After a release with a schema change, compare `latest_version` per instance
  with the manifest. A failed upgrade also shows in CloudPepper's notification
  center.

Full rule: vault `💻 Product/Odoo/Technical/Custom module conventies.md`.
