"""The action executor: the only program that changes the shop.

It runs on the host, where Docker is, has no port and is started and stopped by a person. See `cli`.

| Module | Does |
|---|---|
| `cli`, `settings`, `messages` | the command `copilot-executor` |
| `process` | the loop, the heartbeat and what happens after a lost database |
| `runner` | one approved action: look, check, claim, act, store the outcome |
| `checks` | the rules of the runner, without any input or output |
| `recovery` | whether the shop works again after an action |
| `journal` | the transactions: each change together with its event |
| `shop` | the only module that may import `shop_control` |
"""
