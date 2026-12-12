# Somnium — shared local intelligence

Status: **audit and proposal, revised by the model-selection / priority amendment (2026-12-06). See §11, which supersedes the recommendation in §5 and the ordering in §7. Nothing is implemented yet and Joker has not been modified.**
Every number below was read from Joker's repository or from the running machine; anything not yet measured
says so.

## 1. Joker's verified AI infrastructure

Evidence: `~/Desktop/tools/joker/{config.toml, ARCHITECTURE.md, models/llm/MODEL.md, app/llm/backend.py,
app/llm/manager.py}`, plus `GET /props` and `/health` on the llama-server that was running during the audit.

| Item | Verified value |
| --- | --- |
| Model | Hermes-3-Llama-3.1-8B (Nous Research fine-tune of Llama 3.1 8B), ChatML template |
| File | `models/llm/Hermes-3-Llama-3.1-8B.Q4_K_M.gguf`, 4 920 733 824 bytes, `model.gguf` symlink |
| Quantisation | Q4_K_M (`model_ftype: Q4_K - Medium`), 33 layers |
| Licence | Llama 3.1 Community License (fine for personal use; attribution required if redistributed) |
| Backend | llama.cpp `llama-server` **b12189**, CUDA 12.8 build in `runtime/llama.cpp/` |
| Process model | Child process of Joker on `127.0.0.1:<random free port>`, started by `LlamaServer.start`; dies with Joker (`PR_SET_PDEATHSIG`); nice 10, idle I/O |
| Launch flags (live `ps`) | `-ngl 16 -c 4096 -t 5 -b 256 -ub 256 -np 1 --no-webui --jinja` |
| Context | 4096 tokens, **one slot** (`total_slots: 1`) |
| GPU offload | 16 of 33 layers; rest on 5 CPU threads |
| Memory (Joker's own measurements, MODEL.md) | +2726 MB VRAM, ~3.2 GB RSS, ~9.1 tok/s, load 2.5–8 s |
| Memory (live, this audit) | RSS 3.5 GB; GPU 2748 MiB used of 4096 MiB in total |
| Modalities | `vision: false, video: false, audio: false` — **text only** |
| Embeddings | Not enabled (server not started with `--embedding`) |
| Authentication | None. Loopback only, but any local process that knows the port can use it |
| Interface | OpenAI-style `/v1/chat/completions`, streamed, called from `LlamaServer.chat` with plain `http.client`; cancellation by closing the socket |
| Lifecycle | `LLMManager`: UNLOADED→LOADING→READY⇄BUSY→UNLOADING→UNLOADED/SUSPENDED, ERROR+back-off. Loads when the user is idle (5 min), during light "ambient" use, for chat or events. Unloads for games, OMEN, sims, long compiles, battery, a busy CPU/GPU, low RAM. Joker owns this policy |
| Concurrency | One worker thread, one generation at a time; internal queue with priority `chat 0 < reaction 1 < insight/thought 2 < background 3` |
| Prompts / memory | Joker persona and its SQLite memories (`data/joker.db`) live in `app/llm/dialogue.py`; the backend sees only messages |
| Seams | `LLMManager(backend_factory=…)` is injectable and `backend.py` is documented as "the only module that knows about llama.cpp" |

Facts that shape the design:

1. **The port is random and the process belongs to Joker.** There is no discovery file, so Chrysa cannot attach
   to the running server without either guessing (scanning `/proc`) or a Joker change.
2. **When Joker is closed, there is no model process at all.** Chrysa alone would have nothing to talk to.
3. **One slot.** Two applications sharing it would serialise, and alternating prompts would evict each other's
   prompt cache (`cache_prompt: true` only helps while the prefix stays the same).
4. **Speed is ~9 tok/s.** A 100-token structured answer costs roughly 11 s plus prompt processing. The model is
   far too slow for anything on a keystroke or per-frame path.
5. **The GPU is already tight.** 2.7 GB of 4 GB is used by the desktop plus Joker's 16 offloaded layers. A second
   resident model on the GPU is not possible; Joker's policy already refuses to load when VRAM is short.
6. llama-server b12189 itself supports what a shared server needs: `--api-key`/`--api-key-file`, `--host` with
   **UNIX socket paths**, `-np N` slots, `--sleep-idle-seconds`, `/slots`. The runtime is not the obstacle.

## 2. Somnium's current state

Phases 0 and 1 are complete (progress.md). No model of any kind is used or required today
(`SOMNIUM_MODELS.md`). The native worker is separate from any LLM, and the Phase 2 work (shots, sequences,
subtitles, FTS5 dialogue search, timeline thumbnails) is deterministic. **Phase 2 does not depend on this
document.**

## 3. Feature classification

1 = deterministic · 2 = reuse Joker's LLM · 3 = specialised model · 4 = benchmark first.

| Feature | Class | Notes |
| --- | --- | --- |
| Probe, fingerprints, frame selection, shot detection, sequences | 1 | Signal processing |
| Subtitle extraction and keyword / prefix Dialogue Search (FTS5) | 1 | |
| Timeline thumbnails, Scene Explorer | 1 | |
| Cinematic DNA measurements (palette, contrast, motion, pacing, cut rate) | 1 | Measured, never LLM-generated |
| Visual similarity over indexed frames | 3 → 1 | Image embeddings (CLIP/SigLIP, ONNX); the search itself is cosine over stored vectors |
| Scene Search: image-text matching | 3 | Needs a text *and* image tower in the same space. Joker's model cannot supply either |
| Speech transcription | 3 | whisper.cpp. A text-only LLM cannot hear |
| Parsing simple search queries ("dark rainy night") | 1 first | Keyword/synonym table and filters; **no LLM on the keystroke path** |
| Expanding a vague or atmospheric request into search concepts | 2 | Interactive, accepts ~10 s latency, always falls back to the deterministic parse |
| Natural-language preferences → structured filters | 2 | Output validated against a strict schema; unknown fields dropped |
| Grounded recommendation explanations | 2 | Input is measured features and Library metadata only; the model writes prose, not facts |
| Semantic tags from existing evidence (metadata, DNA, captions) | 2 | Tags are labelled "inferred" and carry their evidence; batch/background priority |
| Theme extraction from subtitles | 2 or 4 | Quality of an 8B Q4 on long dialogue unknown; 4096 context forces chunking. Benchmark first |
| Atmosphere classification from measured features | 4 | A rule/regression model over measured numbers may beat the LLM. Compare both |
| Personal Cinema Curator reasoning | 2 | Interactive, over structured local data |
| Interpreting explicit user feedback | 2 | |
| Optional semantic dialogue search | 3 or 4 | Needs a text-embedding model; the LLM is not an embedder here |

Rules carried over from the amendment: the LLM never produces measurements, timestamps, scenes, quotations or
titles. Its output is parsed into a schema, and each claim is checked against the Somnium store before display.

## 4. Specialised models (none are downloaded)

Each is decided at the start of Phase 3 with the table the amendment requires. Initial candidates only:

| Need | Why Joker's model cannot do it | Candidate | Fallback without it |
| --- | --- | --- | --- |
| Image–text embeddings | Text-only (`vision: false`); no embedding endpoint | SigLIP / MobileCLIP via ONNX Runtime 1.23 (already installed as a runtime) | Scene Search disabled; deterministic similarity and Dialogue Search remain |
| Speech transcription | No audio modality | whisper.cpp `base`/`small` | Embedded and external subtitles still searchable |
| Text embeddings (only if semantic dialogue search proves worth it) | Chat model not served in embedding mode | Compact sentence encoder | Keyword search |

Download size, RAM/VRAM, speed, licence and residency requirement are filled in **after** measurement, with the
user's approval for each download.

## 5. Shared inference architecture — options

Constraints from §1: Chrysa must work when Joker is closed, must not own Joker's backend, must not duplicate
2.7 GB of VRAM, and Joker's behaviour must not change.

**Option A — Chrysa-side client, no Joker changes.**
Chrysa gets a `LocalLLM` client with a provider interface. Provider 1 starts its own on-demand `llama-server`
child (Unix socket, API key, `-np 1`) on Joker's GGUF **read-only**, only when Joker's server is not holding the
GPU (checked via the process list and `nvidia-smi`), and normally CPU-only. The GGUF is memory-mapped, so the
CPU-side weights should share page cache with Joker's process; this is expected, **not yet measured**.
It does **not** share one model instance: both applications loaded at once means two processes, and Chrysa
refuses GPU use while Joker is loaded.
Joker impact: none. Quality of sharing: weakest.

**Option B — Joker publishes its server.** Joker writes a discovery file (socket or port plus key) and keeps
the model loaded while a Chrysa lease is held. One instance, but Chrysa still cannot use the model when Joker
is closed, and Joker's idle-unload and gaming policy would collide with Chrysa's requests. Not recommended:
it makes Chrysa depend on the pet's lifecycle.

**Option C — independent broker (recommended end state).**
A small `systemd --user` socket-activated service owns the single `llama-server`. Joker and Chrysa are clients.

```text
Joker ──────────┐   Unix socket, 0600, per-client key
                ├── shared-llm broker ── llama-server (one copy, Joker's GGUF)
Chrysa/Somnium ─┘   priorities · leases · idle unload · resource policy
```

* Broker holds the resource policy that today lives in `LLMManager` (idle, gaming, heavy work, battery, VRAM
  margin), so the existing protections apply to both applications.
* Slots: `-np 2` with per-app context isolation. The KV cost of the second slot is estimated at ~512 MB from
  Joker's own constant (`KV_BYTES_PER_LAYER_TOKEN = 4096`), **to be measured** before it is accepted.
* Clients register, hold a lease while a request is in flight, and cannot unload the model while another client
  has one. Idle policy releases the model when no client needs it.
* Versioned JSON protocol; request id, client id, priority, deadline, cancel, structured-output schema, status
  (loaded, mode, layers, queue depth, VRAM/RAM). Prompts and histories never leave the client.
* Joker integration is a single `SharedBackend` class matching `LlamaServer`'s interface (`start`, `stop`,
  `alive`, `chat`, `cancel`) passed through the existing `backend_factory`. Joker's `dialogue.py`, memory,
  persona, animations and manager policy stay as they are. `config.toml` gets an opt-in switch, default off,
  so Joker keeps spawning its own server until the switch is flipped.

**Recommendation:** build Option A's client interface first (it is the same interface Option C needs), keep
Somnium's LLM features behind it, and do Option C only if measurement shows that Option A's duplication or
VRAM refusal makes Chrysa's LLM features unusable in practice. Option C touches Joker, so it needs approval.

### Joker modifications (Option C only — approval required, none made)

| File | Change | Why | Compatibility |
| --- | --- | --- | --- |
| `app/llm/backend.py` | add `SharedBackend` beside `LlamaServer` | talk to the broker | existing class untouched |
| `config.toml` | `[llm] shared = false` | opt-in | default behaviour unchanged |
| `app/main.py` / `manager.py` | choose factory by that flag | wiring only | none when flag is false |
| new `tools/` or `~/.config/systemd/user/` unit | the broker service | independent lifecycle | additive |

Test plan before enabling: Joker's existing suite (`tests/`), then live: chat reply, an automatic reaction, a
game/fullscreen unload, a broker crash, with the flag off and on. Less invasive alternative: Option A.

## 6. Isolation

Separate system prompts, message lists, request ids, structured schemas, caches (separate slot), histories and
databases (`somnium.db` vs `joker.db`). Chrysa never sends Joker's persona and never reads `joker.db`; Joker
never receives Somnium prompts. Only the model file path and explicit broker configuration are shared.
Model output is never executed: it is parsed to a schema and validated, and unparseable output falls back to
the deterministic path.

## 7. Priorities and arbitration (design)

`interactive Somnium search` ≈ `Joker chat` > `playback-adjacent work` > `Joker automatic dialogue` >
`Somnium background semantic classification` > `background transcription`. Bounded queues, deadline per
request, background work is cancellable and deferred during playback, gaming and battery (reusing Chrysa's
existing `somnium/resources.py` hysteresis), plus an ageing rule so background work is not starved forever.
A close-spaced request reuses a loaded model; unload only after the configured idle period.

## 8. Graceful degradation

If no model is reachable: Chrysa and Somnium launch normally; every class-1 feature works; class-2 features show
"Language understanding is not available right now" with the deterministic result where one exists. Nothing is
downloaded automatically.

## 9. Benchmarks

**Not yet run.** Required before any claim of savings: combined RAM/VRAM with one vs two processes, page-cache
sharing of the mmapped GGUF, load time, tok/s per slot, `-np 2` KV overhead, latency under simultaneous
requests and during playback, CPU-only speed, idle cost. Method and results will be added here.

## 10. Known limitations and remaining work

* Hermes-3 is a persona fine-tune. Its reliability at strict JSON output is unproven; test with constrained
  decoding (`response_format`/grammar) before relying on it.
* ~9 tok/s limits the LLM to interactive, short, structured tasks and low-priority batch work.
* 4096-token context limits subtitle-based features to chunks.
* Remaining: approval of an option, `LocalLLM` client and schema validator, Local Intelligence settings section,
  benchmarks, per-model decision tables in Phase 3.

## 11. Revision after the model-selection and priority amendment

**Policy changes.** Joker's model is one available resource, not Somnium's brain. Specialised models are
chosen per task on measured quality. Chrysa outranks Joker at every AI level. The global order is: OS/thermal >
gaming and demanding foreground apps > Chrysa playback/decoding > interactive Somnium AI > user-requested
Somnium analysis > automatic Somnium background intelligence > Joker interactive chat > Joker automatic dialogue
and memory work. No fixed VRAM partitions; allocation is demand-driven and verified.

**Consequence for the architecture.** Because Chrysa wins every conflict, a neutral shared broker (Option C) is
no longer the right shape: it would be extra infrastructure whose only job is to arbitrate in Chrysa's favour.
Revised design:

* **Chrysa owns the model orchestrator** (`chrysa/somnium/models/`): a registry of installed models (purpose,
  file, checksum, licence, measured RAM/VRAM, providers), on-demand load/unload, residency minimums, idle expiry,
  batching and affinity, priority queues, cancellation at safe boundaries, crash recovery. Installed ≠ loaded.
  Models run in the native worker or in managed child processes (llama-server for language, ONNX Runtime for
  embeddings/audio, whisper.cpp for speech) so unloading frees memory by process exit.
* **Language model:** use Joker's GGUF read-only through Chrysa's own llama-server child, unless a benchmark shows
  another LLM is substantially better for a needed task (then propose it with numbers). Page cache of the mmapped
  file is shared with Joker's process; this is **not yet measured**.
* **Joker yields on request.** The orchestrator, before loading anything that needs VRAM, reads real free VRAM
  (`nvidia-smi`/NVML). If short, it asks Joker to make way, waits until the VRAM figure actually rises
  (a process exit does not guarantee instant release, so poll with a timeout, never assume), loads its model, runs
  the job, and later lets Joker reload under Joker's own policy. It never kills Joker or any foreign GPU process.

**What Joker already offers (verified in source, no change needed).** A session D-Bus interface
`org.joker.Companion.Command(name, arg)` (what `joker-ctl` uses). `llm unload` calls
`LLMManager.unload_model("command")`, a graceful path: it cancels the running generation, fails the queue to
Joker's callers (who use stock lines), stops the server and returns VRAM to the pre-load value (Joker's own
measurement). Joker's memories are in SQLite and are written by `dialogue.py`, not by the backend.

**Gap that needs a Joker change.** `llm unload` does not set a block, so Joker's idle/ambient policy may load the
model again after `ambient_after_seconds` (default 180 s), in the middle of a long Somnium job. The existing hard
`block()` can be set only through `game`, `sim` or `compile`, which also put Joker to sleep in his room
(main.py line ~121) — wrong for this purpose. Proposed minimal change, **not made, awaiting approval**:

| File | Change | Compatibility |
| --- | --- | --- |
| `app/brain/director.py` (command handler near line 2352) | new `llm yield on` / `llm yield off`: `manager.block("chrysa", on)` for on, `block("chrysa", False)` for off; plus a 15-minute dead-man timer so a crashed Chrysa cannot leave Joker without his brain | additive; no existing command changes; `block()` is the existing tested primitive, and `off` makes Joker follow his normal load policy |
| `tests/` | one test: yield on unloads and holds off loads, off restores policy, timer expires | |

Without it, Chrysa can still run (poll and repeat `llm unload`, check free VRAM before loading) but it can lose
a race with Joker's reload. Joker keeps his animations, movement, stock dialogue and SQLite memory throughout,
because only the LLM manager is affected.

**Phase order.** Phase 2 is deterministic and proceeds now. The orchestrator, the yield handshake and the model
decisions arrive at the start of Phase 3, where each model's decision table (size, RAM/VRAM, speed, licence,
residency, fallback) is filled from measurements on this machine, with your approval before any download.

**Testing to add (observed, not simulated).** Free-VRAM readings before/after Joker's unload and after Chrysa's
load; interrupted Joker generation leaves `joker.db` intact; Joker's reload after `yield off`; no reload during a
yield; simultaneous small models; CPU fallback; playback and gaming protection; crash and suspend/resume;
repeated load/unload leak checks.

### Joker change made (2026-12-06, approved)

`app/llm/manager.py`: new `LLMManager.yield_to_other(on, max_seconds=900)` (uses the existing `block()` with name
`chrysa`, plus a dead-man timer). `app/brain/director.py`: `joker-ctl llm yield` / `llm resume` (silent; the
existing `load`/`unload` are unchanged). `tests/test_llm_manager.py`: two tests. Originals are backed up in
`~/.cache/chrysa-backups/joker-2026-12-06/`. Joker's suite: 303 passed before and after (real-model test
excluded). The running Joker process still has the old code; the command exists after Joker's next restart.
Not yet observed on the live GPU. That check belongs to the orchestrator tests.
