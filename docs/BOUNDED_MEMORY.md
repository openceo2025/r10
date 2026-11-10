# Bounded memory and dreaming (2026-11-10)

The pet can select reference procedures from the knowledge tree by request
words, including ancestor titles and root rules. Set `R10_COMPACT_MEMORY=1` only
for a selected test/profile process to use this retrieval and the last-five-step
checkpoint as decision context. It is off by default until paired model-quality
checks are available: ordinary decisions retain the previous tree/history input.
Each mode preserves the exact current request and saves a screen evidence
checkpoint. No model, input mechanism, or approval rule changes.
The checkpoint is kept in `memory/episodes/<errand>/checkpoint.json`.

Dreaming processes complete journal records oldest first, up to 8,000 rendered
characters. The file/line/content-hash cursor distinguishes records at the same
timestamp. Invalid model output, invalid operations, changed source knowledge,
an oversized first record, or a missing cursor leave the cursor untouched.
`dream_unread` records the remainder at the last successful batch. A subsequent
dream continues it. The model is called once per batch, never in an unbounded loop.
Legacy `dreamed_at` is respected on migration; previously lost text cannot be
recovered automatically. Historical journal files must not be edited or deleted.

Each candidate in `dream-candidates/` names its exact source cursors and base
digest. Operations are validated together before activation, and candidates do
not claim verified execution. The original tree is backed up with a unique name;
tree and state files use same-volume atomic replacement. A `dream.lock` refuses
concurrent processes. After a process crash, inspect that lease before manually
removing it. A crash before the cursor commit may repeat reference learning;
it never replays an operation on the PC.

`rollback_dream(memory, candidate_id)` restores the exact base only if the
current tree is still that candidate's promoted digest. It retires the candidate
and retains the read cursor. Later knowledge is never overwritten implicitly.

`python tools/r10_memory_mcp.py --memory <absolute-memory-folder>` serves three
model-free read-only MCP tools: status, search, and one node. It does not start
embeddings, change memory, drive the desktop, or accept feedback as success.
Astra's independent Knowledge MCP remains separate. Consumers treat retrieved
text as reference data and revalidate it against the current task and screen.

Validation uses scripted models and dry hands. It does not establish cost
savings, production publishing recovery, or live model quality.

The checkpoint preserves the complete current request, including a late correction;
only recent history entries are shortened. Retrieval keeps the entire root's notes
and procedure when they fit. If those shared rules exceed the retrieval budget,
the read-only MCP reports an explicit error and the selected decision process falls
back to the previous tree/history context with a journal diagnostic. It never
silently truncates root rules to make a compact decision fit.
