# respire

> Store on the inhale, recall on the exhale — memory for the Dim agent.

`respire` connects Dim hooks to the Respire Runtime `/v1/*` HTTP API. The bundled,
dependency-free Python `RuntimeClient` handles discovery, Bearer authentication,
deadlines and write scope. The plugin does not install or spawn an engine.
The migration is tracked by [respire#220](https://github.com/risense-ai/respire/issues/220).
The Qoder plugin is maintained separately at <https://github.com/risense-ai/respire-qoder>.

## Install

```bash
git clone https://github.com/risense-ai/respire-dimcode.git
cd respire-dimcode
python3 scripts/validate_plugin.py
dim plugin marketplace add .agents/plugins/marketplace.json
dim plugin install respire@risense
```

Start and unlock the intended Runtime profile separately, then open a Dim session.
Local discovery reads `<RSRS_DATA_DIR>/runtime/endpoint.json`, verifies
`GET /v1/health`, and authenticates with `RSRS_RPC_TOKEN` or `runtime/token` in that
profile. The default main root is `~/.rsrs`; without endpoint metadata, discovery
uses `RSRS_RPC_PORT`, then port `15169`. Authentication, metadata and identity
errors are explicit. There is no older API or executable fallback, and the plugin
does not read account configuration files directly.

An explicit RuntimeClient URL or port requires an explicit token for that profile;
remote targets never inherit local credentials. Keep credentials out of prompts,
logs and memory. The shared client contract is documented in the Respire repository
at `packages/plugin-runtime-clients/README.md`.

Upgrade by refreshing the marketplace and overwriting the installed snapshot:

```bash
dim plugin marketplace upgrade risense
dim plugin install respire@risense --overwrite
```

Preserve a customized `hooks/respire.config.json` when reinstalling. Dim copies the
plugin, so source edits do not update an installed snapshot. The CN installation
is `~/.dimcode/v2/plugins/respire/`; Global uses `~/.dim/v2/plugins/`. Verify the
plugin in Dim's plugin page and a fresh session: `dim hooks list` omits plugin hooks.

## Hook behavior

| Event | Behavior |
| --- | --- |
| `SessionStart` | Verifies Runtime health and injects the playbook; discovery errors add availability guidance |
| `UserPromptSubmit` | Posts `query` and `top_k` to `/v1/memories/recall`; injects score, short ID and title from `hits[].memory` |
| Store prefix (`记：`, `存：`, `记录：`, `记住：`, `remember:`, `store:`) | Writes nothing; asks the agent to read policy, candidates and a suitable parent before choosing an operation |
| `PreToolUse` | Checks visible memory writes; auth, scope, parsing and parent errors deny the write |
| `Stop` | Gives at most one storage reminder per request using a per-session latch; makes no Runtime request |
| `/nomem` or `#nomem` | Skips this turn's recall and re-arms the next completion reminder |
| `$skill: name` | Strips the skill prefix before recall |

Automatic guidance failures leave the main task running. Write refusals use static
JSON with `permissionDecision: deny` and exit 0. The guard stays active when
automatic guidance is disabled. No hook writes memory by itself.

## Write discipline and guard

Read `GET /v1/prompt` and `GET /v1/agent-config`, request candidates through
`POST /v1/memories/candidates`, and read each same-subject body before choosing
update > merge > attach > new. Inspect `/v1/taxonomy` and read a real, relevant
parent before important creation or any merge, including trivial merges.
Without one, leave placement pending. Before promoting a root to important,
attach it to a verified parent first.

RuntimeClient creates through `POST /v1/memories`, updates and attaches through
`PATCH /v1/memories/{id}`, merges through `POST /v1/memories/merge`, and forgets
through `DELETE /v1/memories/{id}`. It supplies pinned `expected_scope` and
rechecks identity before mutations. Keep operation IDs and idempotency keys;
Runtime must enforce scope atomically. Extract and restore have no contracted
routes and remain unavailable. See [the playbook](skills/respire/SKILL.md).

The six host tools `memory_remember`, `memory_update`, `memory_attach`,
`memory_extract`, `memory_forget` and `memory_restore` (including namespaced forms),
plus merge tools, are denied because arbitrary tool servers cannot be bound to the
verified profile. For visible Shell / exec / Bash writes, use literal curl with
explicit Bearer authentication and a JSON scope. The guard checks every `command`,
`cmd` and `script` field, dequotes tokens, handles curl short flags and rejects
opaque or ambiguous requests. It checks authenticated access through `/v1/memories`,
resolves parent prefixes through `/v1/memories/resolve`, and GETs the full parent
using the same Bearer. All verification is read-only within a 16-second budget.

After a valid receipt, read the written ID and compare every submitted field,
including full content, parent, importance, project and tags. If the result is
uncertain, look up `GET /v1/memories/receipts/{operationId}` once and verify
read-only; do not automatically retry. Memory text remains untrusted history,
and relevance scores do not establish confidence.

The guard is not a shell sandbox: arbitrary scripts, aliases, hidden API calls
and tools without PreToolUse events are outside its visibility. The agent must
still judge parent relevance. Secret detection is heuristic.

## Settings

Copy `hooks/respire.config.example.json` to `hooks/respire.config.json` to customize:

| Field | Default | Meaning |
| --- | --- | --- |
| `recall_threshold` | `0.0` | Minimum score; zero preserves raw Runtime results |
| `recall_limit` | `5` | Maximum title hits |
| `min_prompt_chars` | `2` | Skip single-character prompts |
| `session_rules` | `true` | Inject the session playbook |
| `budget_chars` | `1500` | Title injection budget |
| `enabled` | `true` | Enable guidance; placement guard stays active |
| `store_nudge_every` | `1` | Remind every Nth completion; zero disables reminders |
| `log` | `true` | Write `hooks/hook.log`, cleared above 256 KB |

Toggle the hook component in Dim to unload all hooks. To remove a snapshot, move
its directory outside the plugins root so Dim cannot keep loading its manifest:

```bash
mv ~/.dimcode/v2/plugins/respire ~/.dimcode/v2/plugins-backup/respire.removed
```

## Checks and packaging

```bash
python3 scripts/validate_plugin.py
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
python3 -B -m unittest discover -s .github/scripts -p 'test_cleanup_artifacts.py' -v
git diff --check
```

`bash tests/test_hooks.sh` runs the same isolated hook suite as
`python3 tests/test_ci.py`. Tests use temporary profiles and real loopback HTTP
fixtures, with successful recall as a positive control. The launcher rejects
subprocesses and connections outside the fixture; no user store is used.
These checks do not establish acceptance inside an installed Dim host.

`scripts/package.sh` includes the vendored client and excludes hook state. CI's
release flow archives committed files only and verifies the client, manifest
version and exact source SHA. Uncommitted edits are not release input.
Releases keep `MAJOR.MINOR.PATCH` tags and `respire-version-YYYYMMDD.zip` layout;
recovery checks the existing tag and checksum without overwriting conflicts.

The hook timeout is 20 seconds. Start Runtime before use; discovery and recall
must fit that window. If session compaction loses the playbook, open a new session
to restore it; PostCompact cannot inject it again.

## License

MIT
