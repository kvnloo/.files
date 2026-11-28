# Fleet: permanent workers over Tailscale

Phone lifecycle/job API: [Explicit PRoot host lane](PHONE_HOST_LANE.md).
That contract adds durable Stop, event-driven launcher-owned supervision and
leased job recovery. It does not claim Kubernetes membership or always-on Android.
Historical phone verification below is not evidence of current reachability.

<private:host-name> (the desktop) is the controller and the k3s server. Other devices and
Avrea take work through these lanes:

| Lane | For | How | Isolation |
| --- | --- | --- | --- |
| **k3s** (`factory`, `lanes`, `z0` queues) | container workloads, with restricted admission for untrusted namespaces | oss-factory `factory submit`, or a Job with `kueue.x-k8s.io/queue-name` | namespace-specific Pod Security and network policy (docs/k3s/ONBOARDING.md) |
| **MBP Kueue** (`fleet-mbp` namespace, `lanes` queue) | default trusted local/private builds | `scripts/fleet-build --node mbp --mem 2G -- <cmd>` | non-root pod, shared admission budget, read-only host toolchains, writable agentjob HOME/cache |
| **host** | explicit MBP host escape and phone work | `scripts/fleet-build --node mbp-host -- <cmd>` or phone routing | MBP host work must retain a Kueue reservation for its full lifetime; phones retain polite-run |
| **Avrea** (public exact-head CI) | public-source heavy installs, full suites, compiler gates, factory verification | `scripts/fleet-build --node avrea -- <cmd>` | ephemeral runner, public checkout only, no workflow secrets or persisted checkout credentials |

The registry is `config/fleet/nodes.yaml`. Everything here is idempotent:
re-running a command with the same registry changes nothing.

## Kueue workload priority

`fleet-build --class test|build|bench` sets the Kueue workload priority label,
not the fleet hardware capability class. Priorities are 1000, 100 and 10.
Without an override, commands containing pytest select test; requests consuming
the entire live CPU quota select bench; other commands select build. Pytest
takes precedence over the all-CPU rule. Receipts in
`~/.local/state/fleet/runs/<job>.json` record the selected class and queue.

### What Kueue does vs what we configure

Kueue orders waiting workloads by priority and handles cohort borrowing,
reclamation, eviction and readmission. We configure WorkloadPriorityClasses and
two ClusterQueues in cohort `mbp-lanes` in `config/k3s/kueue/queues.yaml`:

| Queue | Owned quota | Preemption |
| --- | --- | --- |
| `lanes` (test/build/legacy) | 4 CPU, 10441814016 bytes | `withinClusterQueue: Never`, `reclaimWithinCohort: Any` |
| `bench-lanes` (checkpoint-safe bench only) | zero; borrows up to the existing lanes budget | no within-queue eviction or reclaim rights |

Tests/builds/legacy workloads are never within-queue eviction targets.
Only benches borrow capacity and are reclaimable when its owner needs it.
The cohort's total CPU/memory budget is unchanged, not duplicated.
Priority orders waiting tests ahead of waiting builds; it does not interrupt
an unsafe running build. There is no custom scheduler or runtime LLM decision.
BestEffortFIFO still permits fitting jobs to advance within a priority.

We rejected v0.20's alpha `PreemptionConfig` victim selectors: enabling an alpha
feature on the only production queue was an unnecessary stability risk.
Stable cohort borrowing/reclamation expresses the required protection.
Kubernetes PriorityClass `preemptionPolicy: Never` would not protect a victim;
it prevents a workload from initiating preemption, not from being evicted.

Benchmarks must opt in with `--checkpoint-safe`. This is a caller contract,
not automatic checkpointing: write completed units atomically beneath the
persistent working directory, and resume them when the command starts again.
Do not append partial measurements to completed results. Kueue may terminate
the pod at any point; do not rely solely on a SIGTERM handler. The source stage
survives eviction and the submitter reconnects to the replacement pod.
`--wait` bounds initial admission only; after admission, Kueue controls subsequent
eviction/readmission without a client wait timer deleting checkpoints.
If an observer exits during eviction, retain the Job and stage for Kueue's
readmission lifecycle; the JSON receipt records the exact recovery path.
Pod termination (including exit 137) is not Job completion: check Workload
Evicted/requeued status before honoring terminal Job conditions. Never delete
an evicted Job or its source merely because its old container terminated.
Unmodified, non-resumable benchmarks are rejected instead of silently losing
progress or pretending that Kubernetes checkpoints arbitrary processes.
Use explicit `--class build` for all-CPU builds, not to disguise benchmarks.
Host-scope bench execution is rejected: a reservation pod cannot safely
stop an independently running host process during Kueue eviction.
Host builds remain in protected `lanes`. Existing legacy jobs stay protected
there; do not move running jobs into the borrowing benchmark queue.

For `--class test` with no explicit node or `--node auto`, direct `pytest`,
`python3 -m pytest`, and `python3 -m unittest` jobs may overflow to the existing
phone Python guest lane when <private:host-name> owned CPU/memory quota cannot fit the request.
This happens before submission, not after replaying a timed-out job. Shell
commands, builds, Bend proofs, explicit MBP choices, and explicit memory requests
above 1GiB stay <private:host-name>. An unspecified 3GiB default remains part of the MBP quota
check but is not a measured phone requirement or a phone resource cap (O10).
Phone selection reuses authenticated guest health and exact source-size disk
admission. Both phone nodes expose the `test` class. The durable receipt records
the placement reason, observed free MBP quota, and selected phone; no phone caps
are applied. Exit 137 is retained with a SIGKILL reason, not silently retried or
asserted to prove OOM without guest evidence. Request explicit memory above
1GiB to keep a memory-heavy suite <private:host-name>.

`--wait 600` returns 75 if initial admission has not happened in ten minutes;
`--timeout` controls runtime, not that wait. Use `--wait -1` for indefinite
observation. Returning 75 after a Job ID was assigned detaches; it does not
delete that queued Job. Explicitly cancel your own Job before moving its work.

Observer interruption (SIGINT, SIGTERM or SIGHUP) detaches without cancelling
the Job or removing its stage. Resume observation with `fleet-build --attach JOB`;
this never submits or replays the command. Use `fleet kill mbp JOB` for explicit
cancellation. Automatic cleanup requires confirmed completion.
Before terminal cleanup, the durable job JSON receipt atomically records the
final Job, Workload, and Pod snapshots under `terminal`, including container
termination reasons such as `OOMKilled`. Cleanup is withheld if that write
fails. A real container OOM is terminal, not a Kueue eviction: use its measured
memory footprint to size the caller's next request; do not blindly retry 137.


For Bend proofs, `fleet-build --node mbp --bend-tools ...` stages only
`~/.bend/{bin,bend2,bendtt}` in a private job HOME and sets `BEND` and `PATH`.
The local `~/.bend/check.json` is never transported.

## Devices (2026-10-20)

| Device | Role | State |
| --- | --- | --- |
| <private:host-name> (i9-10900KF, 24 GB, RTX 3080 Ti) | k3s server, GPU, controller | online; health report-only; server hardening waits on the owner's sudo |
| mbp (i7-4870HQ 4C/8T, 16 GB, CachyOS) | k3s worker; default Kueue build lane | existing HOME/cache workload qualified; see [MBP Kueue](#mbp-kueue-local-builds) |
| omarchy-phone (S25 Ultra, Arch ARM in Omalauncher) | polite worker, host lane only | polite lane installed and verified; k3s cannot run there |
| galaxy-s22plus, alias `s22` (spare S22+, Arch ARM in Omalauncher, guest node `localhost-0`) | polite worker, host lane only | ssh on 8022; explicit light/worker profiles below |
| cursor, cos | unknown Linux devices | offline; identify, then [add a Linux worker](#adding-a-linux-worker) |
| RTX 2080 Super PC, Oracle Always Free ARM VM | future workers | not on the tailnet |

Full facts: `zer0/data/operations/fleet/inventory-20261020.json`.

## Running work

### Default routing (every agent)

Builds and test suites do **not** run on <private:host-name>. Use `scripts/fleet-build`
(`~/.local/bin/fleet-build` on <private:host-name>); the short version for agents is
[BUILDS.md](BUILDS.md).

```sh
cd noop-oura/android && fleet-build --class build --fetch app/build/outputs/apk/full/debug --out /tmp/apk -- ./gradlew assembleFullDebug
fleet-build --node avrea -- bash -lc 'bun install --frozen-lockfile && bun test'
fleet-build --phone -- python3 -m pytest    # an arm64 phone job
```

- Public committed source + heavy verification -> **Avrea first**. Default
  `avrea-ubuntu-latest-4-vcpu` (16 GB); `-4-vcpu-8gb` saves minutes for
  CPU-bound work. Standard GitHub public runners remain the no-Avrea-budget
  baseline and fallback, not a reason to contend for MBP memory.
- Local/private data -> MBP Kueue by default and with `--node mbp`.
  `--node mbp-host` is an explicit host escape, not an admission bypass.
  Gradle/Android defaults remain 6 GiB, 4 CPUs and JDK 17, or `--jdk 21`.
  Requests above the configured queue quota exit 75 before staging.
  Avrea never receives uncommitted local work.
- Phones -> light arm64-safe work (`--light`), not full dependency installs or
  x86 jobs. Boat -> x86 overflow and Docker jobs within its trial allowance.
  Avrea ARM/macOS are available when architecture/native macOS is required,
  not the default: ARM reference-minute cost is 3x x86.
- <private:host-name> only for the GPU or a toolchain that exists only there, said explicitly.
  Admission waits for bounded `--wait` seconds (default 1800).
  `--wait 0` disables queue waiting. Never execute a held CPU build on <private:host-name>.
- Do not wrap MBP Kueue jobs in manual turnstile or quiet flocks.
  Remove outer admission locks from callers. Existing named wrappers should pass through
  to `fleet-build` without locking. Only Kueue reservations authorize admission.
- `--node mbp-host` must acquire a Kueue reservation before host execution.
  Keep that reservation until the host process and its children stop.
  Direct `fleet run` must not bypass this shared admission budget.
- Capabilities (`capabilities:` in the registry) are what a host-lane job finds
  on the node; `fleet run --class X` matches classes or capabilities, and
  `fleet nodes` lists them. `scripts/fleet toolchain <node>` installs the node's
  `toolchains:` (`scripts/fleet-toolchain.sh`: Temurin JDK 17/21 and Bun pinned by
  sha256 in `/opt/fleet`, Android SDK with cmdline-tools pinned by Google's sha1 in
  `/opt/android-sdk`, `/etc/fleet/toolchain.env` sourced by every Linux job);
  `--check` reports only. Gradle caches stay in `<private:local-path>/.gradle` on the
  node; the job's scope is stopped at the end, so Gradle/Kotlin daemons never
  outlive it.

### MBP Kueue local builds

```sh
fleet-build --node mbp --mem 3G --cpus 2 --wait 600 --timeout 3600 -- COMMAND
```

Default non-phone local jobs and `--node mbp` use Kueue.
The parent approved this route after the host-work drain and actual cache workload qualification.
Do not wrap Kueue submissions in host turnstile or quiet flocks.
Kueue owns this backend's admission queue.

The backend submits a suspended Job in namespace `fleet-mbp`, labelled
`kueue.x-k8s.io/queue-name=lanes`. Its LocalQueue points to ClusterQueue `lanes`.
The MBP flavor supplies worker-only placement. CPU work never moves to <private:host-name>.
Both `--mem` and `--cpus` become requests and limits.

`--wait 0` means no queue wait on every node. Kueue permits five seconds for
controller admission, then deletes a still-pending Job and exits 75.
Positive `--wait N` permits at most N seconds of admission waiting.
For MBP Kueue, `--wait -1` explicitly waits indefinitely.
`--timeout` sets the execution deadline after admission. A command exit,
admission timeout, execution timeout and transport failure are different outcomes.
The backend streams pod logs and returns the command's exit status when available.
Keep the exact job ID when results are uncertain. Do not replay an admitted job blindly.

The controller transfers source with tar through <private:host-name> existing fleet-registry
SSH command as `agentjob`. Remote commands use `bash -c`.
Staging is `<private:local-path>/.local/state/fleet/kueue/<job>`.
The pod mounts source at `/work/src` and runs as UID 1001 with `runAsNonRoot: true`.
HOME is `<private:local-path>`, mounted read-write to preserve existing build caches.
Absolute paths under that HOME remain valid across host and Kueue execution.
Trusted jobs can access that account's other files and caches.
Both transports set package-cache environment values to HOME-backed disk storage.
pnpm uses `<private:local-path>/.local/share/pnpm/store`, npm uses `<private:local-path>/.cache/npm`,
and uv uses `<private:local-path>/.cache/uv`.
Host staging uses HOME-backed jobs storage. Kueue staging and the pod's `/tmp`
use per-job HOME-backed disk directories, not host tmpfs.
The image is `busybox:1.37.0`. Host toolchains remain mounted read-only:
`/usr`, `/lib`, `/lib64`, `/opt`, `/etc/fleet` and `/etc/ssl`.
The pod has no service-account token, drops all capabilities, and disallows privilege escalation.
Requested outputs return through the existing `--fetch`/`--out` interface.
`--keep` retains staging.

HostPath requires the dedicated namespace's `privileged` Pod Security admission.
This label does not make the pod privileged. Existing `lanes` and `factory`
namespaces remain restricted. Do not use `fleet-mbp` for unknown repositories.

The approved static `lanes` quota is **4 physical CPUs / 10441814016 bytes** (~9.73 GiB).
After authorized tmpfs cleanup, the measured plan is
`16630620160 - 2147483648 - 2837270528 - 1204051968 = 10441814016`.
Subtract the 2 GiB reserve, frozen idle OS baseline and remaining shared memory
from total RAM. Use the exact result, capped by allocatable, without GiB rounding.
See [the derivation](BUILDS.md). This is not an instantaneous free-memory quota.
Recompute after measured changes rather than assuming additional capacity.
Both `lanes` LocalQueues share that quota, not separate per-namespace budgets.
During migration, factory's MBP CPU and memory quotas are **zero**.
This prevents factory's independent queue from overcommitting the same worker.
Do not restore factory capacity without an explicit shared-capacity plan.
Static Kueue quota does not track concurrent direct host work or changing free RAM.

`.files` owns the namespace and queue declarations in `config/k3s`.
Hermes executor and quackles manifests stay in `hermes-k8s-lab`.
The parent migration removes kind only after the replacement workloads pass
the real k3s readiness proof. Kind retirement remains pending.

### Boat: public x86 verification and overflow

Boat is an ephemeral Ubuntu amd64 worker, not a tailnet machine. Use the same
source, command and output interface:

```sh
fleet-build --node boat --light --src /tmp/reviewed-public-snapshot --fetch results.json --out /tmp/results -- python3 verify.py
fleet-build --x86 --mem 4G --timeout 300 --src /tmp/public-repo -- bash ci/verify.sh
fleet-build --docker --src /tmp/public-repo -- bash ci/docker-test.sh
fleet-build --public --light --src /tmp/public-repo -- python3 -m unittest discover
```

- Prefer Boat for x86 binaries and Docker-dependent jobs. `--x86` and `--docker`
  select Boat unless a node is pinned. They assert that the source is public.
  Docker is not a preinstalled capability claim. Install and check required
  toolchains in the job command.
- Use `--public` for reviewed public-source overflow. Normal routing uses MBP Kueue
  and eligible phones. Only exit 75 before a Job ID exists permits overflow to Boat.
  An allocated job never replays automatically, including exit 75.
- Keep local datasets, private repositories, environment files, credentials,
  GPU jobs and host-only toolchains off Boat. Use `--local-data` to disable
  cloud overflow. Explicit `--node boat --local-data` fails before admission.
  Review all source files and explicit `--input` files before upload.
- `--src` must be a Git checkout. Tracked and unignored files form one tarball.
  Environment files refuse transfer. The archive limit is 32 MiB compressed.
  Boat's JSON file API accepts only 5 MiB decoded. Larger archives use its
  signed raw-upload URL. The host sends no account Authorization header there.
  Signed URLs remain secret and do not enter job logs.
  Keep vendor trees and build caches ignored. `--no-src` can run standalone
  commands without an archive checkout. No host environment is forwarded.
- Boat creates a lease, uploads the archive, runs the command, fetches each
  requested output, and deletes the VM. Fetches reject archive traversal.
  Outputs are archived on the VM, not base64-streamed through command stdout.
  Archives over 5 MiB use Boat's signed raw-download URL; smaller archives use
  the bounded file API. Both paths verify the remote archive's byte count and
  SHA256 before extraction. Receipts retain archive hashes and transport.
  Outputs and receipts remain under `~/.local/state/fleet/runs/JOB/`.
  Each output archive uses a signed raw-download URL, not command stdout.
  Downloads stream through a host temporary file before safe extraction.
  The host forwards no account Authorization header and never logs signed URLs.
  `--keep` is forbidden. Failed jobs also delete their VM.
  A failed command keeps its original exit code if a requested output is absent.
  A successful command with an unfetchable requested output still fails.
- `--mem` and `--cpus` select a provider shape, not a guest process cgroup.
  Requests up to 3 GiB and 2 CPUs use small (4 GB RAM, 2 vCPU).
  Larger requests use default (8 GB RAM, 4 vCPU), with 7 GiB maximum requested
  memory. The command timeout is capped at 450 seconds inside the 600-second
  lease. Dependency installation and output retrieval also consume the lease.
- The shared guard allows **3 compute hours per rolling 24 hours** and at
  most **90,000 total trial seconds**. It reserves 600 seconds for every live
  VM plus the new VM. Provider concurrency is **2**. Prioritize jobs that unblock
  other agents. Do not bypass the guard, create directly, or enable paid usage.
- On provider/budget hold, `--wait` retries outside admission.
  Do not add host quiet or turnstile flocks around Kueue submissions.
  `--wait 0` never means indefinite waiting. Only MBP Kueue supports `--wait -1`.
  Groot never becomes the build fallback.

The [Boat operations guide](BOAT.md) describes the reaper and encrypted-secret
mechanism. The [scoped-key proposal](BOAT-SECRETS-PROPOSAL.md) requires Kevin's
approval. This integration sends no worker credentials.
### Avrea public exact-head lane

The dedicated public repository is
[kvnloo/fleet-runner](https://github.com/kvnloo/fleet-runner), workflow
`.github/workflows/verify.yml`. This is the only dispatch repository used by
`fleet-build`; a target project does not need its own workflow or app installation.
Kevin's Avrea installation covers all 1,292 repositories (console, 2026-10-23).
The dedicated repo has provisioned an Avrea runner successfully. For a future
selected-repository installation, add it through
[the Avrea app installation](https://github.com/apps/avrea/installations/new).

Avrea injects a pip cache URL and may inherit ignored SIGHUP/SIGINT/SIGQUIT.
The executor resets those three POSIX signals to `SIG_DFL` before Bash starts.
It selects official PyPI when `uv.lock` or `poetry.lock` names pypi.org, or
a requirements text file contains hashes; otherwise it retains Avrea's cache.
Use `fleet-avrea --index official|avrea` to override detection. Official mode
sets pip and uv index URLs to `https://pypi.org/simple` and removes inherited
extra/default index overrides. Each receipt records `package_index`.
This prevents uv re-resolution against a different index and restores normal
signal/PTY behavior without modifying target source or dependency versions.

The FX full Zig gate remains on standard GitHub runners: after normalization,
the Avrea run at `9f204fc20931d941a996eecd051c782b7271b131` still had 37 failures
and 13 crashes, including `PrivateStatePermissionsUnsupported`. A separate
Avrea probe ran as UID 1001 on `ext2/ext3`; chmod 000 blocked reads, and both
fchmod and fchmodat2 with AT_EMPTY_PATH worked. Root execution and a general
lack of POSIX modes are therefore ruled out, not established limitations.
The exact FX-specific permission failure remains unresolved; do not bypass
its security checks or treat the shorter failing run as a speedup.
Evidence: [full gate](https://github.com/kvnloo/fleet-runner/actions/runs/40054760995),
[permission context](https://github.com/kvnloo/fleet-runner/actions/runs/40055788512),
[syscalls](https://github.com/kvnloo/fleet-runner/actions/runs/40055663726).

```sh
# Commit and push first. Otherwise select a public SHA explicitly.
fleet-build --node avrea --fetch 'test-results/**' --out /tmp/gate -- \
  bash -lc 'python3 -m pip install -e ".[test]" && python3 -m pytest'
fleet-build --node avrea --repo OWNER/REPO --sha FULL_40_CHARACTER_SHA \
  --runner avrea-ubuntu-latest-4-vcpu-8gb --timeout 1800 -- bash -lc 'make test'
# JSON file: an array of independent shell command strings, each at the same SHA.
fleet-build --node avrea --matrix /tmp/commands.json --parallel 3 -- make test
```

Inputs are a **public** repository, full commit SHA, shell command, runner
label, relative artifact globs, optional command matrix, parallel bound, and
timeout. No local source/data/credentials are transferred. The client rejects
private repos and implicit dirty heads; the workflow independently verifies
public visibility and checks out the exact SHA with `persist-credentials: false`.
Commands execute at the repo root for explicit `--sha`, or in the caller's
subdirectory for inferred clean local heads. Include dependency/toolchain setup
in the command. `--input`, `--keep`, local JDK/resource flags and `--light` are
host-only, not silently ignored.

The client dispatches with `gh workflow run`, correlates a unique request ID
(never someone else's latest run), waits, downloads artifacts, validates
exact-head receipts and returns the command's exit status. Matrix failures do
not cancel siblings. Results include `request.json`, `budget.json`, `run.json`,
`status.json`, and per-job `receipt.json`/`stdout.log` plus requested artifacts.
Queue timeout requests cancellation; ambiguous dispatch failures retain their
budget reservation and must not be blindly replayed. All logs, commands and
artifacts are public: never put secrets or private data in them.

**Runner/account facts:** [labels and RAM](https://docs.avrea.com/runners/),
[rates](https://avrea.com/pricing), [billing](https://docs.avrea.com/billing/).
Linux x86 sizes are 1/2/4/8/16/32 vCPU; ARM 1/2/4/8/16.
`avrea-ubuntu-latest` is 2 vCPU/8 GB, latest currently Ubuntu24.04.
Memory-qualified 4-vCPU/8-GB and 8-vCPU/16-GB variants are cheaper.
`avrea-macos-26-{8,16}-vcpu` uses Apple M5 Max ARM (24/48 GB).
Windows2025 labels are `avrea-windows-2025-{2,4,8,16}-vcpu`; no Windows32 label.
Free-tier job/vCPU caps are lower and usage-dependent, not a published number.
Start at an operator-approved parallel bound of4 and back off on queueing;
this is a discovery policy, not a claim the service guarantees4 slots.

**Monthly guard:** `scripts/fleet-avrea-budget check` runs before every lane
dispatch. At80% used it warns; at95% projected usage it refuses (exit75),
including timeout-based reservations for the requested fan-out. Reference
minutes are priced at Linux x86 2-vCPU/$0.004: x864-vCPU/16-GB costs2x,
4-vCPU/8-GB1.5x, 8-vCPU/16-GB3x, 8-vCPU/32-GB4x, 32-vCPU16x;
ARM is3x its corresponding x86 type, Windows8 costs8x, macOS8 costs20x.
Accounting is per second, not rounded job minutes. Other metered resources
can consume the same free credit.

The initial operator-confirmed baseline is org`z0`, **2,955 remaining of3,000**
at2026-10-23 18:45CDT (23:45UTC), therefore45 reference minutes used.
No card is on file; exhaustion stops jobs, but the guard deliberately holds
earlier. Re-baseline from Kevin's Billing screenshot when a new balance is
provided. No documented CLI billing field supplies this current free balance.
The guard refuses missing/stale/invalid accounting rather than assuming zero.
See `fleet-avrea-budget --help` for the local authoritative snapshot schema,
factory workflow scope and reservation lifecycle. Snapshot/ledger live under
`~/.local/state/fleet/avrea/`, never in public source. Protect that baseline as
operator input; it is not self-reported by target code.
  Incremental accounting covers the configured factory workflows only, not
  unrelated account activity after the screenshot. Unknown live factory jobs
  accrue elapsed runtime; their future usage is not reserved. Locally admitted
  dispatches retain full requested-time reservations until terminal evidence
  settles them. Refresh the baseline after unrelated metered usage. This is
  an admission guard, not a hard all-account billing ceiling.

The request ceiling is 2,000 API calls per full scan, not a repository/run limit.
Use `--max-api-requests N` through `fleet-build --node avrea` for a larger scan.
Successful decisions report `api_requests` and `max_api_requests`. Exhaustion or
incomplete pagination still fails closed. All configured repositories, attempts
and explicit run IDs remain in scope. An operator can record remaining credit
as `allowance_minutes` with `used_minutes: 0` at the screenshot capture time.

Caching is colocated: `actions/cache@v4+` and language setup caches work
without migration; package registries and supported build tools are proxied.
Regular cache quota25GB/repo, LRU eviction, unused entries eligible after7days.
Run a full gate twice and report both timings; do not call a second run a
cache hit without cache evidence. [Cache docs](https://docs.avrea.com/cache/overview/).
The documented CLI (`avr`, Python3.14+) exposes JSON run/job/repo/org inventory,
logs, metrics, caches and SSH (`avr job ssh JOB_ID`); authenticate separately.
SSH is only available while the job is live. [CLI](https://docs.avrea.com/cli/),
[SSH](https://docs.avrea.com/debugging/).

**Security:** dispatch is manual only, no `pull_request_target`, no workflow
secrets, no deployment environments or credentials forwarded to target commands.
Only public code/data is eligible; never execute untrusted fork PR code with
secrets. Target checkout tokens are not persisted. The verification job's
GitHub permission is read-only contents; artifact upload is the only write
service it uses. Existing fork CI conversions live on downstream branches,
never existing project default branches.

### `fleet run`

```sh
scripts/fleet nodes                                  # registry + live load/memory/power
scripts/fleet run --node mbp -- uname -a              # direct CLI, still Kueue
scripts/fleet run -- make test                       # selected MBP also delegates to Kueue
scripts/fleet run --class build --mem 3G --cpus 4 --fetch src/dist -- make release
scripts/fleet run --arch arm64 --tolerate phone -- make test   # allow the phone
scripts/fleet kill mbp <job-id>
```
Direct `fleet run --node mbp` and automatically selected MBP work use the same
Kueue backend as `fleet-build`. This is not a legacy host admission bypass.
`--node mbp-host` selects exceptional native-host execution with a full-lifetime
Kueue reservation. `--no-src`, `--fetch`, `--keep` and `--input` retain their interfaces.


- **Source**: by default `fleet run` sends the current directory. In a git
  worktree it sends tracked and untracked-but-not-ignored files (`git ls-files
  -co --exclude-standard`), so `.git`, build output and ignored files stay
  home. `--src DIR` picks another directory; `--no-src` sends nothing.
- **Placement**: explicit MBP work delegates to Kueue. Automatic host selection
  considers class/architecture, taints, health and live capacity. If it selects MBP,
  execution still delegates to Kueue. Other host/phone routes keep their existing
  live admission checks, including `MemAvailable >= mem_floor + --mem`.
  The lowest `load1 / cpus` wins; phones get a +1 penalty so they only take
  work when the Linux workers are full. The remote side re-checks the floor
  right before starting (exit 75 = "no room, retry later").
- **Limits (native host only)**: `mbp-host` and other Linux host jobs run as `agentjob` in
  `systemd-run --user --scope` with `MemoryMax=--mem`, `MemorySwapMax=512M`,
  `CPUQuota=--cpus` and `timeout`. The whole `agentjob` user slice is capped
  root-side (mbp: 7 GiB, 400 % CPU, 4096 tasks) and cannot reach 10/8,
  172.16/12, 192.168/16, 100.64/10 (tailnet), link-local or ULA addresses.
  Internet works. A job that passes its memory cap is OOM-killed inside its
  scope (exit 137); the host and k3s are untouched.
- **Results**: output streams back and is saved to
  `~/.local/state/fleet/runs/<job-id>-<node>.log`; `--fetch PATH` (relative to
  the job dir, e.g. `src/dist`) copies files back to
  `~/.local/state/fleet/runs/<job-id>/`. The remote job dir is deleted unless
  `--keep`. Exit code = the job's exit code (75 no room/drained, 124 timeout,
  137 memory).
- **Stop**: `scripts/fleet kill mbp <job-id>` stops a native host scope, if present,
  before it deletes the Kueue Job. A host reservation must not end before its process.
  Native execution uses deadline T. Its reservation has deadline T+90 seconds
  so the reservation outlasts host termination grace.
  Host-mode `--keep` retains staging/logs, never a running reservation.
- **Trust**: MBP Kueue and native-host work execute the owner's trusted code.
  Unknown repositories use the restricted `factory` path, not writable agentjob HOME.

## Job classes (k3s)

`scripts/fleet labels` writes `z0.dev/class-{cpu-heavy,build,render}=true|false`
on every node from the registry, and taints <private:host-name>
`z0.dev/host=interactive:PreferNoSchedule`. The per-node Kueue flavors carry the
same labels, so a queued Job with `nodeSelector: {z0.dev/class-render: "true"}`
goes <private:host-name>, as does `class-build`; only genuine NVIDIA GPU resource allocation permits heavyweight <private:host-name> placement
(`config/k3s/smoke/class-job.yaml` proves both). A dedicated node (for example a
future render box) gets a `NoSchedule` taint in the registry, and only Jobs that
tolerate it land there.

## Health

The timer runs `/usr/bin/python3 %h/.local/bin/fleet health`. Install the stamped
`~/.local/bin/fleet` command with `scripts/install-host-storage.sh` before enabling
the timer. The managed unit and `fleet install-timer` use the same command, not
an interpreter or script inside a temporary worktree.

The user-layer installer backs up and retires the known
`fleet-health.service.d/50-admission-owner.conf` override by exact SHA-256.
An edited override is not removed. Check `systemctl --user cat fleet-health.service`
for remaining overrides before diagnosing a mismatch between source and live behavior.

`scripts/fleet health` (a user timer on <private:host-name> every 2 minutes, installed with
`scripts/fleet install-timer`) probes every node with `fleet-node-probe` and
judges it on <private:host-name>:

- tailnet reachable (the probe crossing the tailnet counts), k8s `Ready` and no
  Memory/Disk/PID pressure
- `MemAvailable` and free disk (root, k3s data dir, lane home) above the
  registry thresholds; temperature under 95 C
- `k3s-agent`/`k3s`, `tailscaled`, `sshd` active
- laptops: not on battery under 40%. Phone job admission does not use resource telemetry.
- not in maintenance (`/var/lib/fleet/maintenance`)

After 2 bad checks in a row a `cordon` node is cordoned and annotated
`z0.dev/cordoned-by=fleet-health` with the reason; after 2 good checks it is
uncordoned. A node someone cordoned by hand is never uncordoned. <private:host-name> is
report-only (it hosts the control plane, Kueue and the factory gateway). Phones
are `pause`d: `fleet run` skips them. Reports: `~/.local/state/fleet/health/<node>.json`
and `history.jsonl` (bounded). Warnings (pending updates, reboot needed) do not cordon.

For MBP, the same health entrypoint reconciles **both** Kueue ClusterQueues
`lanes` and `bench-lanes` using native `spec.stopPolicy=Hold`. A cordon,
NoSchedule/NoExecute taint, non-Ready or unknown node condition, pressure, or
failed health probe closes admission immediately, without waiting for strikes.
It reconciles again after health-owned cordon/uncordon; lingering blocking taints
keep admission held. Hold stops new quota handouts, not already admitted work.
Only a Hold acquired from `None` by this guard is restored to `None`, after
health and Kubernetes conditions recover. Pre-existing operator Hold and
HoldAndDrain are not overridden. Ownership and previous policy are recorded in
`z0.dev/fleet-health-queue-hold=mbp:None:v1`; to take over a guard-owned Hold,
remove this annotation while keeping Hold (prefer one atomic API patch).
Changing to HoldAndDrain also abandons guard ownership. Resource-version tests
reject concurrent API changes rather than overwrite them.

Run `scripts/fleet health --node mbp` for one reconciliation, with the existing
KUBECONFIG and permissions to get Nodes and get/patch ClusterQueues. No new flags
or cluster resources are required. `scripts/fleet install-timer` installs the
existing two-minute health timer if absent. Queue/API errors make the health
command fail and are retained in the MBP health report; an unavailable node read
attempts to hold both queues but never releases a hold. An unavailable API cannot
be claimed to have stopped admission. Do not force an uncordon to recover queues.

Offline regression command: `python3 tests/test_fleet_queue_health.py`.

<private:host-name> fleet-owned uncordon also re-reads Kubernetes immediately before acting:
Ready must be True, all pressure conditions False, and no NoSchedule/NoExecute
taint may remain except Kubernetes' own unschedulable NoSchedule taint.
Ownership must still be `fleet-health`. Disk space recovery alone does not
bypass kubelet's DiskPressure hysteresis; failed reads retain the cordon/pause.

Forced test (what the PR verified):

```sh
scripts/fleet health --node mbp --strikes 1 --set min_disk_free_gb=100000   # BAD ... action=cordoned
kubectl get node mbp                                                       # Ready,SchedulingDisabled
scripts/fleet health --node mbp --strikes 1                                # OK ... action=uncordoned
```

## Node hardening (`scripts/fleet-harden.sh`)

`scripts/fleet enroll <node>` copies the scripts to `/opt/dotfiles-k3s` on the
node over root ssh and runs `fleet-harden.sh worker` with the registry's
values, then `fleet-toolchain.sh install <toolchains>` when the node lists any. Each file is written only when it changes; services reload only when
their file changed; nothing reboots. `fleet-harden.sh plan worker|server`
renders everything into a temp dir without root.

| Area | Worker setting | Why |
| --- | --- | --- |
| journald | persistent, `SystemMaxUse=500M`, `SystemKeepFree=2G`, 1 month | logs survive reboots, never fill the disk |
| sshd | key-only, `PermitRootLogin prohibit-password`, `MaxAuthTries 3`, `LoginGraceTime 20`; agentjob: keys in root-owned `/etc/ssh/fleet_authorized_keys/agentjob` with `from="<<private:host-name>>",restrict`, no TTY/forwarding | a job cannot add keys or open tunnels |
| ufw | incoming deny; `2222/tcp` on tailscale0 **from <private:host-name> only**; k3s 10250/8472 on tailscale0 | LAN sees nothing; the tailnet sees only k3s ports |
| fail2ban | **not installed** | password auth is off and 2222 accepts only <private:host-name>'s address, so there is nothing to brute-force; a ban list could only lock <private:host-name>'s agents out |
| k3s | `Restart=always`, no start limit, `OOMScoreAdjust=-900`; kubelet `system-reserved`, `kube-reserved`, `eviction-hard memory.available<1Gi,nodefs<10%,imagefs<10%`, `eviction-soft 1536Mi/1m` via `/etc/rancher/k3s/config.yaml.d/50-fleet.yaml` | pods together are capped below RAM (mbp allocatable 14.0 -> 11.5 GiB) and evicted before the host starves |
| logind (laptops) | lid close on AC does nothing | a closed laptop keeps working; on battery the default applies and health cordons it under 40 % |
| agentjob | own user, home 0700, no groups (not docker/wheel), password locked, lingering user manager, slice caps + IP deny | host jobs cannot see the owner's files, docker or sudo |
| updates | `fleet-updates.timer` daily: `checkupdates -d` downloads, writes `/var/lib/fleet/updates.json` | see below |

### Groot model farm memory boundary

`config/systemd/user/z0-farm-llama.service` owns the existing
`/workspace/z0-farm/llama.cpp-b11270` router and its model children. Model
files/symlinks remain in `/workspace/z0-farm/models/router`; this change does
not download models or compile llama.cpp. Apply only this service with
`scripts/apply-z0-farm` from the merged `deploy/live` checkout.

The 2026-10-24 host snapshot measured 25,082,167,296 bytes RAM, a farm
cgroup peak of 9,376,071,680 bytes, and 8,227,745,792 bytes currently swapped
out (with 1,480,888,320 bytes resident). These are different measurements,
not an additive peak. Previously both memory and swap were unlimited.
The farm now starts reclaim at 6 GiB, is capped at 8 GiB RAM and 512 MiB
swap across the entire service cgroup, and has normal OOM preference
`none`. An OOM terminates the farm group rather than leaving model children.
The router admits one resident model instead of two and sleeps idle children
after 120 seconds instead of 900. The largest backing model is 9,001,752,960
bytes; GPU offload does not prove every model/request fits the RAM boundary.
Oversized requests may lose the farm, not consume unbounded host memory.
Prompt checkpoint cache RAM is explicitly limited to 512 MiB instead of the
installed binary's 8192 MiB default per child. This is not the GPU KV context
size; context 8192 and two parallel slots remain unchanged.

These bounds are containment, not a reservation or model throughput claim.
The existing `<private:host-name>-admit` 6144 MiB available-RAM reserve, PSI and swap gates
remain unchanged for new jobs. No desktop slice or compositor is changed.
After applying, inspect `systemctl --user show z0-farm-llama.service` for
`MemoryHigh`, `MemoryMax`, `MemorySwapMax`, `MemoryCurrent`, `MemorySwapCurrent`
and `ControlGroup`; `/models` shows router availability without loading weights.

### Updates policy (CachyOS/Arch)

Arch has no security-only channel and an unattended `pacman -Syu` can break a
node (manual interventions, partial kernel/module states), so updates are
**downloaded automatically and applied on purpose**:

1. Daily, the node downloads pending packages into its cache and records counts
   (`pending`, `kernel_pending`, `core_pending` for openssh/openssl/glibc/sudo/
   systemd/tailscale, `reboot_required`). `fleet health` shows them as warnings.
2. `scripts/fleet update mbp` shows them; `scripts/fleet update mbp --apply`
   cordons and drains the node, runs `pacman -Syu --noconfirm`, and uncordons
   only if it succeeded. It never reboots; after a kernel update health warns
   `reboot required` until the owner reboots.
3. Apply at least weekly, and the same day when `core_pending > 0`.

### <private:host-name> (server)

Needs the owner's sudo, once (it restarts the k3s server, a short API blip;
pods keep running):

```sh
cd /workspace/.files-k3s
sudo scripts/fleet-harden.sh server --restart-k3s \
  --kubelet-arg system-reserved=cpu=2,memory=4Gi --kubelet-arg kube-reserved=cpu=1,memory=1Gi \
  --kubelet-arg 'eviction-hard=memory.available<1Gi,nodefs.available<10%,imagefs.available<10%' \
  --kubelet-arg 'eviction-soft=memory.available<1536Mi' --kubelet-arg eviction-soft-grace-period=memory.available=2m
```

It sets journald, key-only sshd (only because `~/.ssh/authorized_keys` exists;
console login is unaffected), the k3s unit drop-in, kubelet reservations,
the update report and the k3s firewall ports. It does not touch <private:host-name>'s port 22
exposure or anything else on the desktop.

## Adding a Linux worker

For the RTX 2080 Super PC, the Oracle VM, and cursor/cos once identified:

1. On the device: install Linux (CachyOS, or Ubuntu 24.04 arm64 on Oracle), then
   `tailscale up` (Oracle: `--advertise-tags=tag:worker`), and `ufw enable` with
   `ufw allow in on tailscale0 to any port 22 proto tcp` if you use Tailscale SSH.
2. From <private:host-name>, prove access: `ssh root@<tailnet-ip> true` (Tailscale SSH; approve
   the check URL once) or put <private:host-name>'s key in `/root/.ssh/authorized_keys`.
3. Add the node under `nodes:` in `config/fleet/nodes.yaml` (copy mbp; set
   `ssh_port: 22` for the first enroll, `arch`, `classes`,
   `capabilities`/`toolchains` if it should build, kubelet reservations sized
   to its RAM) and a `node-<name>` flavor in
   `config/k3s/kueue/queues.yaml`. Its `tailnet_ip` goes only in the untracked
   `~/.config/dotfiles/hosts.private.yaml` (see `config/hosts.private.example.yaml`).
4. Join k3s (docs/k3s/ONBOARDING.md "Joining an agent"), then from <private:host-name>:
   ```sh
   scripts/fleet enroll <name> --port 22     # hardening; opens 2222 for <private:host-name>
   # set ssh_port: 2222 in the registry
   scripts/setup-k3s.sh admit <name>         # isolation proof, untaints
   scripts/fleet labels && scripts/setup-k3s.sh kueue
   scripts/fleet health --node <name> && scripts/fleet run <name> -- uname -a
   ```
5. GPU box: `sudo scripts/setup-k3s.sh gpu` on it, label `z0.dev/gpu=<model>`,
   add `render` to its classes.

Oracle notes: arm64, so container images must be multi-arch; open nothing in
the Oracle security list (tailnet only); the VM is reclaimed when idle, so keep
the `fleet-updates` timer and a cheap k3s workload on it.

## Phones

Phones run trusted host-lane work through native Android adb by default.
`fleet run --node s22|s25 -- CMD` submits a detached native job and returns its ID.
`omarchy-phone` remains an alias for the S25. Discovery checks hardware identity
with `ro.serialno`, prefers USB, and discovers changing wireless ports via mDNS.
Health uses adb battery/thermal facts only. Guest SSH or a dead Omalauncher
LinuxService cannot pause native work. See [PHONE_HOST_LANE.md](PHONE_HOST_LANE.md).

Phones: no agent resource caps; Android manages battery/thermal/RAM. Enforced by Bend law O10 / z0-guard phone-caps.

Native jobs run as Android shell, with job timeout and owned process-group cleanup.
Only battery below 2% while not charging blocks resource admission. There are no
CPU, RAM, nice, or thermal caps. Android has no Linux Python/Bash/Git userland.
Use `fleet run --node s22 --guest -- CMD` to select the existing Linux PRoot
executor explicitly. That guest preserves owner pause/call hooks and mise tools.
`touch ~/.config/fleet/pause` stops guest work, not native adb jobs.

### Phone audit and routing (2026-10-23)

Use `fleet-build --node galaxy-s22plus --phone --guest --wait 0 -- COMMAND`
for Linux-userland S22 work, or replace the node with `s25` for S25.
The following audit records the opt-in guests, not native Android capabilities.
Source inventory stays in `config/fleet/nodes.yaml`. There is no resource mode switch.

Both guests expose Python 3.14.8 and Git 2.56.0. S25 has Node 24.21.0 and
Bun 1.3.14 under mise. The wrapper preserves mise discovery when payload HOME changes.
S22 package provisioning installed Node 26.12.0, Bun 1.4.3, Go 1.27.3,
Rust/Cargo 1.99.1 and GCC 16.1.1. A real fleet job executed every version command.
The transaction downloaded 184.73 MiB and installed 869.06 MiB in 519.775 seconds.
Neither phone initially exposed Zig.

S25's stale package database initially produced 404 errors. The owner approved
a full guest `pacman -Syu`, not a partial refresh. Before that operation,
explicit and complete package lists recorded 61 and 338 entries at
`~/.local/state/fleet/package-snapshots/20261023-162245-omarchy-phone/` on <private:host-name>.
Copies remain in the retained guest upgrade job
`~/fleet-jobs/20261023-162338-a645/src/pre-upgrade-{explicit,all}.txt`.
The admission check confirmed 64% battery and charging.

The full upgrade updated 49 packages, then installed Go 1.27.3,
Rust/Cargo 1.99.1 and GCC 16.1.1. The entire job completed in 197.41 seconds.
PRoot reported skipped systemd hooks and symlink-permission warnings.
The transaction exited 0, the existing Tern/SSH services remained reachable,
and a subsequent real compiler job passed. No Tern binary or session restart
command was issued. The existing fleet maintenance flag blocked other jobs
through the package transaction and was removed only on success.

| Job | Phone routing |
| --- | --- |
| Owner-owned Python suites, scans, Git work | Prefer phones when MBP is queued. |
| Node/Bun tests | Both phones have native runtimes. Keep dependencies arm64, not copied x86 node_modules. |
| Go/Rust tests | Both phones run native compilers. Keep dependencies arm64-native. |
| Bend-C or Zig cross-builds | Not qualified. No measured Bend/Zig result. Never execute x86 outputs. |
| Docker, k3s, cgroup-dependent tests | Unsupported inside PRoot. Use a real Linux worker. |
| Large memory jobs | Android manages phone memory. Explicit caller resource values are job metadata, not admission caps. |
| GPU inference | Not qualified. S22 and default S25 Vulkan enumerate CPU llvmpipe. Forced S25 Freedreno finds no GPU. |

Bun package installation must avoid PRoot hardlink emulation. Use
`bun install --backend copyfile` and invoke an already-installed native compiler
directly, such as `node_modules/.bin/tsgo`, rather than another `bunx` install.
FactoryScale reported a real S25 OpenCode qualification at `7e399379`
(`20261023-163855-1ddd`): 562 packages installed in 15.13 seconds with copyfile,
then 133 tests passed with 747 assertions in 4.59 seconds under job-local Bun 1.4.2.
The later bunx compiler install expanded `.l2s` pointers and reached sampled
RSS 2012 MiB against a 1 GiB request. The memory guard correctly returned 137.
That typecheck was NOT_RUN, not a source failure.
The leftover job cache refused PRoot cleanup. Accessible entries measured
345 KiB, not a complete size because some pointers returned EPERM. The phone
still had 15 GiB free and all slot locks were free. Do not retry that expansion
or recursively delete unrelated guest data to remove the isolated cache.
For uv, set `UV_LINK_MODE=copy`. FactoryScale's initial S25
`20261023-165620-f753` downloaded CPython 3.13.13 but failed venv seeding before
tests because of hardlink emulation. Its accessible leftover size was 2824 KiB
with nine inaccessible paths, while the filesystem retained 14 GiB free.
The corrected copy-mode job `20261023-165805-1b96` passed 19 study tests,
three manifest tests and the real producer/consumer check in 30.88 seconds.
These are peer-reported qualification results, not tests rerun by PhoneFleet.

S22 uses key-only SSH at `$S22_TAILNET_IP:8022` (`ssh s22`), even when its Android
Tailscale app is offline. Self-ADB uses `_adb-tls-connect._tcp` mDNS.
Never touch its launcher UI for a build. Worker affinity excludes core 7.

S25 guest SSH/Tailscale and its audio supervisor were already reachable.
Pinned ADB port 36065 was stale. Read-only
`avahi-browse -rt _adb-tls-connect._tcp` found port 38547.
Guest `adb connect $S25_ADB_HOST:38547` and `getprop ro.product.model` confirmed
SM-S938U before pinning the new serial. Starting only the existing worker runsv
restored fleet-worker without restarting Tern or SSH. Its tracer was the
persistent PulseAudio PRoot.

S25 has Termux, but ADB run-as refuses its non-debuggable package and its private
runtime directory denies access. No native Termux llama.cpp or GPU compute is
reachable from the current fleet connection.

Initial admissions refused S25 at 34% discharging and S22 above 40 C with
thermal status 3. The S22 queue exhausted 15 minutes without a payload.
These are admission holds, not CPU runtime measurements. The owner then chose
the explicit worker overrides above. Charging is recommended, not required.

Qualification uses the same two-file snapshot of this repository's
`tests/test_fleet_phone_lane.py` and `scripts/fleet-polite-run`. The eight tests
exercise real wrapper execution, slot exclusion, aggregate memory admission,
light-mode gates and the explicit worker override. Android telemetry inside
the unit tests is an isolated fixture, not evidence of hardware performance.

| Node | Eight-test payload | Observed command wall | Job ID |
| --- | ---: | ---: | --- |
| S25 `omarchy-phone` | 25.704 s | 33.124 s | `20261023-161317-97f0` |
| S22 `galaxy-s22plus` | 45.526 s | 55.319 s | `20261023-162125-2eb0` |
| MBP <private:host-name> (1 CPU, 512 MiB) | 25.384 s | 87.87 s including quiet-lock wait | `20261023-165950-0d0c` |

All three jobs exited 0 and printed matching source hashes:
runner `d44ad6da0a61a4b78e3fab95ffc109a99d74df83b2f9af8c81f2859594b4aaa9`,
tests `28140676e82c236c7e3e06a55b9fb183c05b36324c56b905405a87ecf2249427`.
Logs remain under `~/.local/state/fleet/runs/JOB-NODE.log` on <private:host-name>.
Phone wall figures measure the direct fleet invocation. <private:host-name> observed command
wall includes the external quiet-lock wait, so it is not a normalized fleet-only
comparison. Its persisted job log confirms all eight tests and exit 0.
The MBP attempt used `--wait 0` inside the shared lock. Any admission retry
must release the locks and sleep outside them.
This suite includes wait-based concurrency tests. Do not treat these numbers
as a CPU or GPU ranking. Source-transfer size also matters: shipping the whole
dotfiles tree previously cost S25 118.041 seconds end-to-end for a 26.180-second
payload. The measured comparison therefore sends only the required real files.

Native qualification ran Go's real `crypto/sha256` standard-library tests,
then compiled and ran three Rust checks for arm64 target, threads and filesystem
I/O. Both used a 1 GiB request, `GOMAXPROCS=3` and `go test -p 1 -count=1`.
The Rust checks are an explicit compiler/runtime smoke fixture, not a product
test suite or a Bend benchmark.

| Node | Go/Rust qualification fleet wall | Job ID |
| --- | ---: | --- |
| S25 after full guest upgrade | 33.203 s | `20261023-162830-a54a` |
| S22 after toolchain installation | 243.123 s | `20261023-162459-bbe0` |

Each job passed Go's suite and all three compiled Rust checks. These first-build
figures include compiler startup/cache population and PRoot overhead.
S25 additionally printed its Node/Bun versions. Do not infer a general CPU
ranking from these jobs. GPU enumeration after S25's Mesa 26.2.5 upgrade still
reported only CPU llvmpipe, and forced Freedreno still found no physical GPU.

No APK, Android setting or launcher UI was changed by this fleet work.
After a wireless-debugging port change, discover mDNS, connect guest ADB,
confirm the model and update the pinned serial.

### Galaxy S22+ (`galaxy-s22plus`, alias `s22`)

The spare S22+ (SM-S906U1) runs the same polite lane as the S25. Differences:

- Its guest is the tailnet node `localhost-0` (`S22_TAILNET_IP`); the Android
  Tailscale app node `galaxy-s22` (`S22_ADB_HOST`) is the same phone. There is no
  Tailscale SSH in this guest: <private:host-name> reaches it with key-only OpenSSH on port 8022
  (`ssh s22`; the host key is pinned in <private:host-name>'s `~/.ssh/known_hosts`). The
  registry says `ssh_port: 8022`.
- Omalauncher ships Tern 0.9.5 at `/opt/tern/tern/tern` and launches it
  directly, so the S25's `~/.local/bin/tern` wrapper (which starts tailscaled,
  sshd, the daemon and remote serve on the S25) does not apply. The clone script
  copies only the S25's start helpers and the peer-credential shim, and installs
  the supervisor below.
- Worker mode uses cores 0-6 and four slots, reserving core 7 for its launcher.

Rebuild or repair it from <private:host-name> (idempotent):

```sh
. ~/.config/dotfiles/private.env   # tailnet addresses: see config/private.example.env
scripts/fleet-phone-clone.sh "root@$S25_TAILNET_IP" "root@$S22_TAILNET_IP" --port 8022 --model SM-S906U1
scripts/fleet nodes && scripts/fleet health --node s22
scripts/fleet run s22 --no-src -- uname -a
```

Verified 2026-10-20:
- `fleet nodes` lists `galaxy-s22plus`.
- With the pause file, the run was refused with `paused by ~/.config/fleet/pause`.
- In a historical owner-pause drill, a running polite-run job stopped after `touch ~/.config/fleet/pause`.

### Service supervision on phones without systemd

The guest has no systemd (so Tern's own `tern remote install --user`, a systemd
user unit with `Restart=on-failure`, cannot work there), and PRoot kills every
process a session started when that session's PRoot exits (`--kill-on-exit`).
`setsid`, `nohup` and double forks do not escape it: tested on the S22+, all
three stayed traced by the window's PRoot and died when its Recents card was
swiped away. So supervision has to live in the longest-lived session
Omalauncher has, and restarts have to be event-driven, not polled.

That session is Omalauncher's PulseAudio PRoot (`AudioBridge.kt`): the launcher
starts `pulseaudio` as soon as Linux is up, with the screen on or off and no
window open, and restarts it whenever it exits. Its PATH puts `/usr/local/bin`
first, so `scripts/fleet-phone-keepalive.sh` installs:

- `/usr/local/bin/pulseaudio` (`config/fleet/phone/pulseaudio-hook`): runs
  `fleet-phone-supervise up --adopt` detached, then execs `/usr/bin/pulseaudio`.
- `~/.local/bin/fleet-phone-supervise` (`scripts/`): the supervisor, busybox
  runit (`pacman -S busybox`; Arch has no s6/runit/dinit packages). One `runsv`
  per service in `~/.local/share/fleet/sv/<service>` (`config/fleet/phone/sv/`),
  services in the foreground: `tailscaled` (userspace networking), `sshd -D -e`,
  `tern remote serve --user --no-iroh` (with the peer-credential shim). runsv
  restarts a service the moment it exits (`wait4`; runsv wakes once an hour,
  svlogd every ~45 min, the supervisor never). `./finish` restarts at once
  unless a service dies three times in a row within 30 s of starting, then backs
  off 1, 2, 4 ... 60 s. The supervisor waits on its runsvs with `wait -n` and
  restarts one that dies. `up --adopt` from the PulseAudio session takes over a
  supervisor that started in a shorter-lived session (a login shell).
- Services started some other way (Tern's S25 wrapper, by hand) are adopted,
  not killed: the run script blocks on the old pid (util-linux `waitpid`, a
  pidfd) and starts its own the moment it exits. Installing never restarts
  anything.
- `tailscaled` gets two extra guards, both found on the S22+: its startup can
  block forever in a netlink `recvfrom` (`netmon.New` -> `syscall.NetlinkRIB`;
  Android), so the run script kills it if its socket is not there in 20 s and
  runsv starts it again; and it can wedge on SIGTERM under PRoot, so the run
  shell stays its parent, turns runsv's TERM into a KILL after 5 s, and
  `setpriv --pdeathsig KILL` takes it down if that shell dies. Restart it with
  `busybox sv restart ~/.local/share/fleet/sv/tailscaled`, never `kill <pid>`.
- `/etc/profile.d/zz-fleet-autostart.sh`: login shells run `up` only when no
  supervisor runs (the next PulseAudio start moves it into the audio session).

Commands (in the guest): `fleet-phone-supervise status|up|down`,
`busybox sv status|restart|down|up ~/.local/share/fleet/sv/<service>`. Logs:
`~/.local/state/fleet/supervise/{log,events}` (supervisor and every exit with its
restart delay), `~/.local/state/fleet/log/{sshd,tailscaled}/current` (svlogd,
2 x 256 KiB), `~/.local/state/tern-remote/service.log`. Off switch:
`touch ~/.config/fleet/no-autostart`. The old 60 s watcher
(`fleet-phone-autostart --watch`) is gone; the installer stops and removes it.

Measured on the S22+ (2026-10-20, 10-minute idle windows, `/proc/<pid>/stat`):

| | old 60 s watcher | runit supervisor |
| --- | --- | --- |
| keep-alive CPU | 2.78 s per 10 min in the watcher tree, plus about the same again in its PRoot tracer (~0.42 s CPU per check, measured over 10 checks) | 0 ms: supervisor and 3 runsv 0 ctx switches; svlogd 10 ms |
| wakeups | 1218 ctx switches per 10 min, ~20 execs per minute | 0 (runsv: 1 per hour) |
| restart after a kill | next tick, up to 60 s (28 s measured) | sshd 0.2-0.4 s, `tern remote serve` 0.4-0.5 s (listening); tailscaled process 0.2 s, backend Running 2-4 s |
| launching window swiped away | services in that window died; back at the next tick if a watcher survived elsewhere | pids unchanged (supervisor in the audio session) |

IDLE_WHOLE_APP_PLACEHOLDER

### Keep-alive: what kills the guest, and what stops it

Omalauncher holds its Linux guest in one app process with a `specialUse`
foreground service (`LinuxService`, the "Linux session running"
notification). The service is `START_NOT_STICKY`, and only the app's
`MainActivity` starts Linux. So once Android kills the process, the guest stays
down until the app is opened again. Every guest process lives inside the PRoot
of the window that started it (`--kill-on-exit`).

The S25's `dumpsys activity exit-info dev.omalauncher` (Oct 11-20) shows what
killed it:

| Cause | Seen | Countermeasure |
| --- | --- | --- |
| `LOW_MEMORY` (lmkd), even while the service runs (importance 125) | 6x | none from adb: no root, so the app's oom score cannot change. Keep the guest's memory down. App fix below |
| `REMOVE TASK`: card swiped out of Recents | 1x | Recents card > **Lock** (Samsung "keep open"). Swiping a Linux *window* card also closes that window and kills every service it started |
| Samsung `AL_Kill : over 1 slots` while cached | 1x | foreground service plus the Doze/background whitelist below |
| `PACKAGE UPDATED` (APK reinstall) | 8x | expected. Reopen the app afterwards |
| Doze/app standby cutting network for the app uid | S22+ was not whitelisted | `deviceidle` whitelist (the uid now sits in netpolicy's power-save allowlist) |
| Android 12+ phantom-process killer (a cap of 32 child processes per app; every guest process counts) | S22+ had it on (default) | `settings_enable_monitor_phantom_procs=false`, `max_phantom_processes=2147483647` |

`scripts/fleet-phone-keepalive.sh root@<guest-ip> [--port N]` runs on <private:host-name> and
is idempotent. `fleet-phone-clone.sh` calls it too. It installs:

- **Android side** (`scripts/fleet-phone-android-harden`, through the guest's
  own adb, or from <private:host-name> with `-s ip:port`). For `dev.omalauncher` and
  `com.tailscale.ipn`: `deviceidle` user whitelist,
  appops `RUN_ANY_IN_BACKGROUND`/`RUN_IN_BACKGROUND` allow, standby bucket
  `active` if lower. Phone-wide: the phantom-process killer off. Each change
  records its undo command first. `... status` shows the current state; `... undo`
  restores the originals. Undo files (original values) are in
  `~/.local/state/fleet/android-harden/<model>-<serial>.undo.sh` on <private:host-name>
  (S25: `SM-S938U-R5CY93G2WNH`, S22+: `SM-S906U1-RFCTA1RZAQY`, also in the
  S22+ guest). Run with `ADB_SERIAL=<current ip:port> sh <file>`.
- **Guest side**: the runit supervisor and the PulseAudio hook (see Service
  supervision above).
- **Health** (`fleet health`, <private:host-name> timer every 2 min). On phones, the probe reports
  `services` = tailscaled / sshd / tern-remote / fleet-supervise (pidfiles and
  /proc, no systemd; `comm`, not `exe`, since another PRoot session sees every
  exe as proot's loader) and `supervisor_session` (a warning unless `audio`). <private:host-name> adds `tern remote doctor <user>@<ip>`, and, when
  <private:host-name>'s adb reaches the phone (`android.adb_host`), whether Omalauncher's
  service is up and whether the screen is on. Any of these down makes the node
  BAD. Log: `~/.local/state/fleet/health/phone-keepalive.jsonl` (bounded).
  `android.revive: true` (off by default) reopens Omalauncher only when the guest
  is truly down: the ssh probe failed, `tern remote doctor` failed, and the
  app's foreground service is gone; only while the screen is off, at most every
  15 min. Linux startup runs the PulseAudio hook, so the services come back
  without any window. Restarting a dead service is the guest supervisor's job.

Verified 2026-10-20:
- S22+ (supervisor, 19:06-19:33): see the table above. Installing adopted the
  running sshd/tailscaled/remote serve without restarting them; the first kill
  of each handed over in 0.2-2 s. Killing the window that ran the escape test
  left the supervisor and all service pids unchanged.
- S22+ caveat found while testing: tailscaled restarts sometimes hung in
  netlink before opening its socket (tailnet down ~19:08-19:13 and ~19:23-19:27
  while testing; Omalauncher itself was not frozen: `procState=4`, oom adj 200,
  `isFrozen=false`, `LinuxService isForeground=true` with Settings in front). The
  start watchdog now retries those; 6 forced restarts in a row all came back.
- S25 (owner using it): installed only; all three running services adopted,
  supervisor in the audio session, no service restarted. No kill tests there.
- S22+: Doze forced with `force-idle` while the screen was off
  (18:24:10-18:25:02, then someone woke the screen). ssh, the same sshd/serve
  pids and `tern remote doctor` auth stayed ok. Service pids were unchanged
  through 18:30.
- `dumpsys netpolicy`: both apps' uids are in the power-save allowlist (S22+
  10339, S25 10756).
- S25 not Doze-tested: the owner was using it.

Owner steps (adb cannot do these):
1. Recents: lock the Omalauncher card. Swiping a Linux window card no longer
   matters for the services (they live in the PulseAudio session); swiping the
   launcher itself kills the app process and everything with it.
2. Settings > Battery > Background usage limits > **Never sleeping apps**: add
   Omalauncher and Tailscale (Samsung's own list).
3. After the app is killed (update, low memory), open Omalauncher once; Linux
   start runs the hook, no Terminal tile needed. The real fix is in the app:
   branch `feat/keep-linux-running` on `kvnloo/omalauncher` (a sticky
   `LinuxService` that relaunches Linux, a boot receiver, and a
   `~/.config/omalauncher/session` script supervised like PulseAudio, all behind
   `~/.config/omalauncher/keep-running`). Draft upstream PR text:
   `docs/fleet/omalauncher-keep-running-pr.md`.

Freezer: Android's cached-apps freezer (`use_freezer=true`,
`freezer_cutoff_adj=850`) only freezes cached processes. Omalauncher runs at
oom adj 200 with its foreground service, so it is never frozen while
`LinuxService isForeground=true`; nothing was changed. If the service is ever
lost, the app becomes cached (freezable and killable) and only reopening it
helps; disabling the freezer phone-wide would not keep Linux alive.

### Setting up another phone like the S25

1. Install Omalauncher (`kvnloo/omalauncher`, app id `dev.omalauncher`) and let it
   create its Arch Linux ARM guest. Turn on Tailscale inside the guest (its own
   userspace node) and keep the Android Tailscale app signed in.
2. Let <private:host-name> in: append <private:host-name>'s `~/.ssh/id_ed25519.pub` to the guest's
   `/root/.ssh/authorized_keys` and run `sshd` there (port 8022 if 22 is taken).
3. Battery access: Android Settings -> Developer options -> Wireless debugging ->
   Pair device with pairing code; in the guest `adb pair <IP:port> <code>`, then
   `adb connect <IP:port on the Wireless debugging screen>`; `adb devices` must
   list it as `device`.
4. From <private:host-name>: `pacman -S --needed python` in the guest if missing, then
   `scripts/fleet-phone-clone.sh "root@$S25_TAILNET_IP" root@<guest-ip> --port <port> --model <model>`.
   Add the phone under `nodes:` (copy `galaxy-s22plus`) and its `tailnet_ip` to the
   untracked `~/.config/dotfiles/hosts.private.yaml` (see `config/hosts.private.example.yaml`).

## Tailscale SSH

`fleet` uses key-only OpenSSH on 2222 and does not depend on Tailscale SSH.
Interactive `<private:host-name>` on :22 still uses Tailscale SSH `check` mode, which
expires every 12 h. The ACL change that fixes this properly is in
`zer0/data/operations/fleet/tailscale-acl-proposal.md` (owner edit).

## Rollback

- Host lane on a node: `userdel -r agentjob; rm -r /etc/ssh/fleet_authorized_keys /etc/systemd/system/user-1001.slice.d`.
- Any hardening file: delete it (`/etc/systemd/journald.conf.d/50-fleet.conf`,
  `/etc/rancher/k3s/config.yaml.d/50-fleet.yaml`, `/etc/systemd/system/k3s-agent.service.d/50-fleet.conf`,
  `/etc/systemd/logind.conf.d/50-fleet-worker.conf`, `fleet-updates.{service,timer}`),
  `systemctl daemon-reload`, restart the matching service.
- Health timer: `systemctl --user disable --now fleet-health.timer`.
- Phone lane: `rm -r ~/.local/lib/fleet ~/.config/fleet ~/fleet-jobs` in the guest.

## O10 enforcement and retired services

Run `scripts/setup-phone-caps-hooks.sh` once per clone. Tracked pre-commit and
pre-push hooks invoke `z0-guard phone-caps` against the exact staged or pushed
Git tree. A missing guard blocks publication. ServiceWatch independently checks
the installed fleet source as a deterministic invariant.

The 2026-10-24 retirement archives the unused mesh-keel template at
`config/systemd/archive/20261024/hermes-mesh-keel.service`. It is outside active
unit lookup paths. Live unit archives, cron before/after receipts and exact
rollback commands are in
`operations/host-hygiene/RETIREMENT-20261024.md` under the operations data tree.
Do not reactivate archived experiment services as part of fleet enrollment.

## Artifact lease timer and disk pressure

`config/fleet/artifact-leases.json` fixes the controller targets: <private:host-name> owner
`kvn`, strict SSH alias <private:host-name> (hostname <private:host-name>, owner `kvn`, home `<private:local-path>`),
and Android hardware identities S22 `RFCTA1RZAQY` / `SM-S906U1` and S25
`R5CY93G2WNH` / `SM-S938U`. Existing SDK adb transports are discovered without
port scanning, pairing, UI interaction or changes to serving paths.

`scripts/artifact-lease-controller.py --output /ABS/reports` gathers all four
reports. Add `--enroll` for seven-day retroleases from now; add `--apply` only
under authorized cleanup. Linux execution ships the same `artifact-leases.py`
and existing #63 `worktree-reaper.py` classifier together; there is no second
Linux deletion policy. Core receipts remain at
`~/.local/state/artifact-leases/core/NODE`, controller reports at the requested
output directory. A node transport/identity failure is a nonzero controller
result with a per-node error receipt, never permission to delete.

Native Android has no Python requirement. Its shell inventory covers only
`/data/local/tmp/fleet-jobs/*` and `/data/local/tmp/edge-probe-*`, excludes
symlink entries, inspects lease sidecars and probes process stat/cwd visibility.
Any denied process read is explicit unknown visibility; all native entries stay
KEEP. Native `--apply` is an explicit safe no-op with zero would-reap bytes, not
a claim that lease expiry or complete live-reference classification was established.

Phone reports nest `guest` (the same Python core over strict SSH) and `native`
inventory, summing would-reap bytes. S25 guest is pinned to
`root@${S25_TAILNET_IP}` (filled from the private overlay), Python hostname `localhost`, home `/root`.
S22 alias `s22` timed out during identity discovery; its null hostname is
deliberately failclosed pending an observed identity and config update.
Unavailable guest/native lanes retain the other lane's receipt and mark the
report incomplete; incomplete reports produce a nonzero controller result.
Repeatable `--node s22 --node s25` restricts a real apply to those nodes.

The report-only `artifact-leases.timer` checks every five minutes. It targets
<private:host-name>, MBP and S22 only; S25 is excluded pending its separate cleanup review.
It neither enrolls leases nor deletes artifacts. `--monitor` runs each node
hourly otherwise and immediately on a check below 10% free space.

Report mode enumerates fixed-root children without HOME or descendant scans.
Each item gets a separate receipt with liveness UNKNOWN and size UNKNOWN;
metadata allocation is not recursive payload size. Known bytes and unknown-size
counts are distinct. Reports never authorize removal. SSH actors have a
110-second lifetime bound and a disconnect cleanup trap.

**10% is explicit configuration, not measured calibration and not a
resource cap.** Pressure does not shorten leases or override live/unknown
protection; expired-oldest removal remains the core's ordering policy.
Timer runs serialize through a controller lock; the core has its own lock.

### MBP worker-stage retention

`scripts/fleet-stage-retention.py` is a separate Groot-controlled actor for
`<private:local-path>/.local/state/fleet/kueue/fleet-mbp-*` only; it never touches
Kevin's home, arbitrary jobs, or Groot source archives. No worker Kubernetes
credentials or sudo are required. Groot needs existing all-namespace read access
to Jobs, Pods and Kueue Workloads; SSH uses the existing strict registry transport
as unprivileged `agentjob`. API/SSH failures abort, never authorize deletion.

Generate the explicit bounded plan (default is read-only):

```sh
python3 scripts/fleet-stage-retention.py --output <private:mount-path>/tmp/mbp-stage-plan.json
```

Only expired, valid spool leases with durable terminal **Job** evidence qualify.
Attempt `exit` files never prove completion. Explicit keeps without expiry or
with a future/invalid `keep_until`, missing leases,
host scopes, unfinished Workloads, all queued/suspended/live Jobs and references
inside their command/env/volume JSON preserve stages.
New receipts also require `fetch_completed=true` and elapsed `retention_until`
when present. Expired numeric `keep_until` releases the receipt's keep only;
lease expiry and every other safeguard remain mandatory. Legacy keeps without
an expiry remain protected.
Requested exports must match current Groot fetched content byte-for-byte.
Symlinks, foreign ownership,
filesystem crossings, special files and unavailable owner-process visibility
fail closed. Metadata identity is checked again at the deletion boundary, and
lease/log/receipt material is archived outside the stage before removal.

After stopping submitters and other cleanup actors, inspect the plan and apply
within five minutes; this acknowledgement is mandatory because API observation
alone cannot prevent a concurrent submitter from referencing an old cache:

```sh
python3 scripts/fleet-stage-retention.py --apply-plan <private:mount-path>/tmp/mbp-stage-plan.json --submissions-quiesced --output <private:mount-path>/tmp/mbp-stage-applied.json
```

Apply re-reads API liveness and fetched content, then removes only unchanged
identities explicitly listed as `would-delete`. The owned
`fleet-stage-retention.service`/`.timer` use automatic expired-only retention.
Provisioning must install these units from its selected immutable source;
activation and automatic apply require the shared submission/retention lock,
not a blind timer executing `--submissions-quiesced`. No live installation is
performed by this change.

Managed Groot submitters use `fleet_stage_lock.submission_lock()` (shared)
on `~/.local/state/fleet/stage-retention.lock` around stage publication and Job
creation; retention holds the exclusive side. Provisioning can select:

```sh
python3 scripts/fleet-stage-retention.py --automatic --output <private:mount-path>/tmp/mbp-stage-automatic.json
```

This mode holds that lock across report, explicit identity-plan construction,
fresh API observation and remote apply. Do not activate it before the producer
lock integration is deployed. It does not override leases or explicit keeps.
This protocol coordinates managed Groot producers only; arbitrary manual
`kubectl` submissions, foreign controllers or uncoordinated SSH writers are
outside its guarantee and must be quiesced during cleanup.


After source settles and the parent authorizes deployment, coordinate the
deploy window with WorktreeReaper-2, FarmFix and ServiceWatch-2, then run:

```sh
bash scripts/install-artifact-leases.sh --activate
```

The installer reads committed source into an immutable SHA directory, backs
up owned unit links, and enables the report-only lease timer. It leaves
`worktree-reaper.timer` unchanged. The classifier, archive/report behavior
and immutable worktree-reaper live links remain intact. It does not restart
phone services. Deletion mode requires a separate review and authorization.
For a read-only four-node receipt after authorization to run the core:

```sh
python3 scripts/artifact-lease-controller.py --output "$HOME/.local/state/artifact-leases/reports"
```

Controller tests (run <private:host-name> together with the settled core tests):
`python3 -m unittest discover -s tests -p 'test_artifact_lease*.py'`.

### MBP kubelet disk policy and recovery

The MBP registry sets image GC high/low thresholds to 80%/70%, disk eviction
soft thresholds to 12% available with a two-minute grace, and hard thresholds
to 10%. Memory thresholds and the 2% minimum disk reclaim margin remain.
`fleet enroll mbp` forwards those exact kubelet arguments; source edits alone
do not apply them. Enrollment requires root SSH <private:host-name>'s configured port
and can restart its k3s agent. It is an owner-operated maintenance action, not
permission for an agent to change privileged settings.

<private:host-name>, the owner can inspect inaccessible stores and prune unused images:

```sh
sudo du -xm --max-depth=1 /var/lib/rancher/k3s/agent /var/lib/kubelet /var/log/pods
sudo k3s crictl rmi --prune
```

Then, from Groot using the configured root SSH key:

```sh
scripts/fleet enroll mbp
```

Do not lower eviction thresholds or force-uncordon a pressured node. Space
recovery must first clear kubelet's DiskPressure condition and hysteresis;
the existing fleet-owned recovery path then uncordons and releases only its
own Kueue Holds. A completed deadline receipt may have `pods=[]` because the
Job controller removed an unscheduled Pod. Its durable terminal record now
includes Job events and those Pods' scheduling events, not just containers.

Kueue submission also checks the queue and live Node before creating a remote
source stage. A held/unschedulable worker waits under `--wait`, or returns 75
without staging for `--wait 0`; `--wait -1` waits indefinitely. Direct Python
test overflow treats a held queue or unavailable Node as unavailable capacity.

New terminal receipts retain confirmed fetch completion and completion-relative
expiry. `mbp.stage_retention.completed_hours` defaults to 24; debug `--keep`
expires after `keep_hours` (72). Legacy keeps without an expiry remain protected.
Fetch failures retain the Job/source and cannot trigger automatic client cleanup.
After a normal merge, `scripts/install-host-storage.sh --activate` installs the
stamped producer lock, fleet entrypoints, and hourly automatic stage-retention
timer together. Do not activate retention against old unlocked producers.

## Coding-agent launch isolation

Use `agent-launch NAME EXECUTABLE [args...]` for Tern panes and direct shell
launches. It resolves the executable before entering an agent.slice scope,
preserves arguments and exit status, and refuses an unbounded launch if the
user manager is unavailable. An explicit `AGENT_LAUNCH_INLINE=1` is reserved
for intentional container use, not desktop fallback. Existing agent.slice
children do not create nested scopes. Each new session gets MemoryHigh=2G,
MemoryMax=4G and MemorySwapMax=512M; the aggregate policy is 8G/10G/2G.

After a normal deploy/live merge, run `python3 scripts/apply-agent-oom`
first, then `python3 scripts/apply-agent-oom --apply`. The installer refuses
to mutate when current usage exceeds 8GiB or current+swap exceeds 9GiB.
It backs up and removes only the two conflicting user.control MemoryHigh
and MemoryMax override files, snapshots the complete five-file installed
closure into `~/.local/lib/files-live/<sha256>/`, links only that release and
daemon-reloads. The stamp covers paths, contents and executable modes; a
tampered existing release is rejected. No installed link points at a worktree.
It never restarts a service or moves existing PIDs.
If staging is reported, wait for jobs to finish naturally; do not kill them.
Newly configured limits do not prove every old scope has a per-session cap.

Explicit Tern pane commands are:
`tern new tab --cwd DIR -- ~/.local/bin/agent-launch omp ~/.local/share/tern/omp/bin/omp`
and `tern new tab --cwd DIR -- ~/.local/bin/agent-launch hermes ~/.local/bin/hermes`.
The HUD uses this same seam. The managed OMP installer also owns Tern's absolute
`~/.local/share/tern/omp/bin/omp` entry, so saved `--restore` commands and Carly's
use of that entry cannot bypass `agent-launch`. Carly's model and harness are
unchanged. Existing processes are not moved or restarted, and their previously
charged heaps are not retroactively contained. See the root README's
**OMP executable ownership** section for staging-profile upgrades and rollback.
A report-only placement guard still detects other bypasses.

No user-unit desktop `ManagedOOMPreference=avoid` is installed: systemd ignores
UID-owned preferences for root-ancestor swap victim selection. These workload
limits reduce the failure mechanism, not a universal no-OOM guarantee; the
privileged reservation/candidate-policy proposal is in the private operations
`<private:host-name>-oom/SYSTEM-OOMD.md`. Keep <private:host-name>-admit's RAM reserve gate unchanged.
