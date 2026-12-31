# Shop control

What the fault injector and the action executor both need to look at and change the running ShopLite demo: compose,
the settings file and the lock, the deploy tags, and clearing the network faults of one address. It knows nothing about
what was injected, and a test keeps it that way.

`shop_control.shop.Shop` is what the executor uses. Everything runs inside `Shop.lock()`.

## The control folder
`data/shoplite-control/` in the main checkout, shared by every worktree: the lock and `demo.env`, the settings that
differ from the compose defaults, with the token of the Toxiproxy API. Pass it with `--env-file` whenever you run
`docker compose up` by hand. A `demo.env` still in `data/shoplite-runtime/` is moved over the first time the lock is
taken.

## Tests
```powershell
uv run pytest -q   # no Docker
```
