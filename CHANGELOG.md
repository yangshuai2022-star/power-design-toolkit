# Changelog

This file keeps the **maintained product history**. Detailed debugging notes, one-off migration instructions, CI result snapshots and binary release artifacts are intentionally kept out of the source documentation tree; Git history, Pull Requests, Actions and Releases provide that archive.

## 9.9.0 — 2026-10-22

### Added — Power Stage Designer workspace

- adds a dedicated launcher entry and `power-stage-design` desktop/headless entry;
- provides nineteen direct stage models plus existing LLC half/full-bridge entry,
  connected component schematics, V/I waveforms, total/AC RMS and branch stress;
- adds target-driven parameter suggestions, twelve calculators, six strict-CCM
  loop plants and five exact compensation networks with finite amplifier effects;
- reanalyzes actual selected/rounded components and explicit operating/tolerance
  corners with complete point identity and per-metric worst cases;
- saves validated input/model/controller/device snapshots and recomputes on load;
  exports current HTML reports and waveform CSV with stale-result protection.

### Added — Source-backed and integrated magnetics

- imports four source catalogs with explicit part/geometry/formula provenance,
  missing-data and conflict gates; connects powder-core selection, source-specific
  PFC calculation, saved inputs and reports, plus the LLC reference catalog;
- adds integrated LLC transformer-leakage resonance beside the separate-Lr default:
  coherent Lp/Ls/M-to-APR conversion, physical core flux, winding-field feasibility,
  shared magnetic loss/thermal accounting, actual desktop/save/report consumers;
- keeps characterized core and turns locked during optimization; preserves user
  capacitor values and distinguishes FHA/EDF display projections from accepted
  time-domain flux/loss data. Synthetic examples do not certify physical hardware.

### Improved — Shared LLC, PFC and digital evidence

- connects accepted-period LLC waveforms to semiconductor, magnetic, capacitor
  and damping consumers, and preserves actual effective-plant replay identity;
- connects qualified signed TTPL switched-cycle records to device, capacitor,
  thermal and report consumers without losing native I²/VI integration;
- preserves exact H(z), leading-zero delay, causal FRA response and generated-C
  validation through candidate application, sessions and export;
- fixes late-worker/modal result ownership, component linkage, switched dead-time
  current paths and reverse-current feedback; strengthens real Qt teardown tests.
- adds cooperative model-comparison cancellation and an explicit execution budget;
  actual HB/TD checkpoints release cancelled work without weakening convergence
  or publishing cancelled, timed-out or stale partial results.

### Release and engineering boundary

- published on `2026-10-22` from pinned commit `2bf8f6e823ad526d85b61518e25fc3e4a40520bf`
  (Actions Run `39421045389`, Ubuntu/Windows/macOS test gates and Windows x64 /
  macOS arm64 frozen-bundle qualification passed; the general auto-publish
  workflow in `build-release.yml` remains paused);
- DAB covers forward power-command voltage loops (no raw phase-command or
  reverse-power loop); Vienna uses ABC control; T05/T11/T18 exact TI executable
  policies remain PARTIAL; each other topology retains its explicit
  ideal/small-ripple/domain limits. No complete TI parity, vendor-model accuracy,
  real measurement or hardware safety acceptance is claimed;
- missing loss terms remain UNKNOWN; source convergence is not a PF/THD performance
  pass, and software/model evidence does not replace hardware validation. See
  [feature matrix](docs/PSD_FEATURE_MATRIX.md),
  [validation](docs/PSD_VALIDATION_REPORT.md) and [status](docs/PSD_DEVELOPMENT_STATUS.md).

## 9.8.1 — 2026-10-18

### Fixed — Smart Control limits and evidence

- uses the active controller's actual output limits and reachable FM range for
  static PCMD headroom; missing absolute limits remain UNKNOWN;
- preserves explicit CONDITIONAL / UNKNOWN evidence and evaluates the same
  nominal PI across retained, compatible LLC/TTPL operating points;
- carries constraints, per-point results, conditional reasons, exact controller
  identity and model signatures through Apply and existing C99/research exports;
- invalidates stale candidates and evidence after model, input, controller or
  selected-operating-point changes.

### Added — Reopen complete LLC/TTPL control sessions

- saves full-precision controller/model inputs, hidden sampling and timing
  fields, retained operating points, constraints and historical evidence;
- reopens LLC project JSON and TTPL control sessions as historical data; requires
  model recomputation and fresh candidate generation before explicit Apply;
- validates session versions, fields and resource limits, rejects malformed
  files before changing the current session, and saves files atomically.

### Engineering boundary

- software/model evidence is not hardware validation; missing frequency,
  pole-stability and uncollected operating-point evidence remains explicit;
- no new hardware measurements, real ISR timing qualification or float32
  validation are included. See [Smart Control evidence and sessions](docs/smart_control_common_corners.md).

## 9.8.0 — 2026-10-15

### Added — DAB TPS and three-phase PFC engineering

- adds automatic DAB operating-point calculation, periodic waveform replay,
  sampled voltage-loop modeling, reference/load steps and PWM-verified
  constrained TPS optimization;
- adds three-phase two-level SVPWM/dq control and SRF/DDSRF/dual-SOGI PLL
  comparisons with diagrams, lock transients, ABC outputs, CSV and C99;
- extends two-level/Vienna analysis with device/inductor/capacitor RMS and peak
  stress, configured loss terms, PF and low-frequency ITHD.

### Added — Magnetics and multi-harmonic controllers

- adds selectable quasi-PR compensation at harmonics 1/3/5/7/9/11 with
  branch/combined Bode, float32 coefficients and C99 functions;
- adds searchable core/bobbin presets and legacy reference records with source
  tracking, measured magnetic-loss comparison and complex-impedance fitting;
- includes an optional, independently tested 3C90 residual model with explicit
  material/domain limits; unproven surrogate TPS search remains excluded.

### Fixed — Result integrity, models and desktop navigation

- invalidates failed/stale controller and loss-report exports and ignores old
  PFC worker results after newer requests;
- replaces sample-grid-sensitive DAB Cp differentiation with event-based RLC
  propagation, and matches the linear plant to the time simulation's discrete
  capacitor-energy update;
- fixes LLC three-phase waveform signal selection and preserves visible page
  parameters in Run Current;
- opens the launcher maximized with all six entries visible and keeps author
  contacts in the existing upper-right toolbar row without a separate banner;
- repairs controller-integration test doubles for the current keyword API and
  cleans up the waveform graphics scene before parent-widget destruction,
  preventing the reproduced Qt shutdown crash;
- uses theoretical DC gain for step metrics and reports insufficient response
  windows instead of false settling times; C99 verification accepts renamed files;
- preserves manual LLC tank/turns-ratio inputs, requested frequency grids and
  denominator signs; rejects non-finite coefficients and reversed limits;
- bases Web nominal stability on the kernel sampled-pole/margin checks and marks
  unqualified delay envelopes UNKNOWN; keeps control reports tied to their own
  operating point, supports Unicode metadata and counts every switch position;
- restores the global PR export action after successful automatic recalculation
  and omits unused zero-valued manual tank fields in automatic Web designs.

### Release and engineering boundary

- pins Qt bindings to the last published 6.11.2 baseline after the unbounded
  6.12.0/Python 3.11 candidate aborted during post-test garbage collection;
- joins update-check workers before parent/application teardown, suppresses
  callbacks to closed owners and writes startup proof only after worker cleanup;
- synchronizes package/runtime/version-test/README to 9.8.0; Windows x64 and
  macOS arm64 packages remain subject to full CI and frozen-executable gates;
- retains LLC/TTPL exact H(z), FRA tuning maps, C99 and MATLAB/Python research
  export capabilities from earlier releases;
- DAB Cp is a periodic power map, not a full Cp transient model. TPS ZVS remains
  UNKNOWN. Missing device/core/ESR inputs produce partial loss/efficiency
  results. Software and data-based checks do not establish hardware validation.

See [desktop/model audit](docs/UI_ALGORITHM_AUDIT.md) and
[engineering scope](docs/engineering-expansion.md) for evidence and limitations.

## 9.7.0 — 2026-10-05

### Added — Measured FRA PI experiment map

- binds strict CSV imports to exact PI coefficients, units, sample period and operating point;
- displays measured rounds and local predictions separately on a sparse Kp×Ti map with Bode comparisons and configurable Fc/PM/GM targets;
- checks held-out scans against prior predictions and preserves portable JSON sessions and measured CSV data; recommendations never apply hardware settings or claim global optimality.

See [FRA tuning map](docs/FRA_TUNING_MAP.md) for the workflow and measurement limits.

### Added — Reproducible controller research exports

- adds one-click standalone MATLAB and Python research scripts to completed LLC and TTPL PFC control analyses, including PFC current/voltage/both-loop selection;
- preserves analyzed controller coefficients, sample times and model provenance for manual and applied controllers, with embedded frequency-response checks;
- distinguishes rational continuous/discrete models from complete-loop frequency-response data, retaining delay and approximation boundaries without hidden fitting or changes to control math.

See [Research model export](docs/RESEARCH_MODEL_EXPORT.md) for dependencies and model boundaries.

### Verification boundary

Python research scripts were executed in regression tests. MATLAB scripts were reviewed and structurally checked; MATLAB runtime execution was not available. Sparse measured FRA points and local predictions are not global-optimum or hardware-validation claims.

## 9.6.0 — 2026-10-04

### Added / integrated — Desktop engineering workflows

- connects PFC V3 line-cycle, PF/THD, zero-crossing and dual-loop engineering results to the desktop workflow;
- adds SPICE automatic readiness detection, explicit backend diagnostics and a recheck path after environment changes;
- connects exact-controller candidate comparison and explicit application to the maintained control workflow, preserving coefficient identity;
- retains the existing shared loop-model and exact H(z) analysis authorities rather than introducing a parallel controller calculation stack.

### Fixed — Portable CJK font discovery

- accepts the default JP face of Linux Noto CJK font collections when Matplotlib does not register their SC face, preserving Chinese Bode-cursor glyphs without weakening rendering tests.

### Release metadata

- synchronizes package, runtime, version regression and README to 9.6.0;
- publishes through the maintained full-regression, real-ngspice and verified Windows x64 / macOS arm64 packaging gates; existing tags are preserved.

### Engineering boundary

Automatic candidate synthesis remains Tustin PI only. Frequency-domain candidate comparisons do not establish time-domain response or hardware validation. SPICE execution requires an available shared libngspice installation; readiness detection does not install or bundle that dependency. Existing PARTIAL / APPROXIMATION / UNKNOWN model boundaries remain in force. Packaged GUI self-tests establish software startup and resource integrity, not hardware sign-off.

## 9.5.0 — 2026-09-26

### Added — Smart Control V2

- exact `LoopModel` façade on the LLC digital-loop Bode authority (no second math stack);
- TimingModel ownership including consumed `pwm_update_delay_s`, phase/gain budgets, Ms/Mt, multi-crossover status;
- Solution Map V2 annotations, Robust/Balanced/Fast candidates, robustness aggregation API;
- Exact H(z) / float32 verification and Loop Chain / Evidence expert view;
- docs: `SMART_CONTROL_V2_{AUDIT,ARCHITECTURE,VALIDATION}.md`.

### Added — PFC Engineering V3 (round 1)

- unified closed-loop `PFCLineCycleResult` + InstantPoint + explicit convergence status;
- PF/THD engine with `PF ≈ DPF × DistortionFactor`, THDConvention, distortion localization;
- Zero Crossing analyzer (min-pulse / dead-time / sensor-offset, isolated regressions);
- PFC Smart Control V3: loop separation, 2×fline marker, Ms/Mt, phase budgets, Exact H(z) handoff;
- docs: `PFC_ENGINEERING_V3_*.md`, `PFC_PF_THD_V3.md`, `PFC_ZERO_CROSS_V3.md`, `PFC_SMART_CONTROL_V3.md`.

### Release metadata

- synchronizes package/runtime/version-test/README to **9.5.0**; existing tags are preserved.

### Engineering boundary

Smart Control V2 and PFC V3 round 1 do not claim hardware validation. Magnetics/loss/worst-case envelope, FRA plant source and full Guided corner meshes remain PARTIAL/deferred. Averaged CCM models, APPROXIMATION dead-time/min-current bounds and UNKNOWN distortion causes stay explicit. Software/packaged self-tests are not hardware sign-off.

## 9.4.2 — 2026-09-25

### Fixed — Windows release-test encoding

- writes the release-test CHANGELOG fixture explicitly as UTF-8, correcting the Windows CP1252 / UTF-8 mismatch that blocked v9.4.1 before Windows packaging;
- adds regression coverage for both CP1252 and UTF-8 default text encodings without weakening archive, runtime, or release checks;
- aligns package/runtime/version-test/README metadata to 9.4.2; existing tags are preserved;
- retains the complete V9.4 Smart Control feature set: eight-step Guided System Design, Fc–PM Solution Map integration, LLC envelope/constraint/ZVS/FHA–TD foundations, loss summaries and PFC magnetic tooling;
- retains the v9.4.1 packaging corrections: shared engineering data, verified frozen startup outside the source tree, fresh platform evidence, and both-platform draft-before-publication gates;
- no power-stage or control algorithms are changed in this patch. Full Windows/macOS CI and packaged self-tests remain required before publication.

### Engineering boundary

Software test success, packaged startup, model correlation and hardware validation remain distinct. Existing PARTIAL / APPROXIMATION / UNKNOWN model limitations are unchanged. The incomplete v9.4.0 release and failed v9.4.1 attempt are not recommended downloads; use the newest complete release.

## 9.4.1 — 2026-09-25

### Fixed — Complete and verified Smart Control desktop release

- includes shared `engineering_data` in both PyInstaller bundles, fixing the missing `brand_taxonomy.json` startup failure observed in the v9.4.0 macOS executable;
- replaces launch-only self-test invocation with a cross-platform subprocess verifier that waits, checks the exit code and requires a fresh version/platform/resource-hash report;
- extends the frozen self-test to construct Guided System Design in addition to all four Expert workspaces;
- retains the outer macOS `.app` directory in the ZIP;
- prevents partial public releases: both platform jobs must succeed, both archives and taxonomy contents are verified, and all assets are uploaded to a draft before remote sizes/digests are checked and publication is enabled;
- publishes machine-readable platform evidence and `SHA256SUMS.txt` with the two packages;
- adds negative regressions for failed/hung children, absent or incorrect reports, missing platforms and wrong bundled data;
- retains all V9.4 Smart Control and LLC engineering changes; no power-stage or control algorithms are changed in this packaging correction;
- preserves existing tags and marks the incomplete v9.4.0 release as superseded after the correction is published.

### Engineering boundary

These changes validate software packaging and startup, not hardware performance or the accuracy of every model. The PARTIAL / APPROXIMATION / UNKNOWN boundaries documented for V9.4 remain unchanged.

## 9.4.0 — 2026-09-25

### Added / integrated — Smart Control and engineering workflow

- integrates the previously unmerged `feature/v9.3-guided-smart-control-ui` work, including original feature head `ae58161b11c4246e7a81e25b25a9260ec065030d`;
- expands Guided System Design into eight explicit steps: topology, power stage, sensing, ADC, modulator, timing, controller and review, while retaining the Expert workspaces;
- adds live engineering summaries, explicit sensing/timing views, guided-definition re-entry and Solution Map interaction improvements;
- adds LLC operating-envelope, constraint and worst-case engines, plus charge-balance ZVS margin evaluation;
- adds critical-point FHA/time-domain comparison, convergence-aware evidence, waveform-loss provenance, lumped electro-thermal iteration and two-stage optimization foundations;
- adds LLC/PFC loss-summary views, component validation/brand taxonomy, PFC ferrite-inductor design and a persistent user-core library;
- includes the four LLC engineering audit/model-validation documents and associated regression tests;
- fixes the source launcher filenames/behavior, restores the explicit FRA Loop Designer button, and derives the launcher version badge from the runtime version.

### Release validation hardening

- removes an always-true optimizer ordering assertion and adds deterministic envelope/TD rejection-consumer tests;
- synchronizes package/runtime/version regression/README to 9.4.0;
- adds mandatory release-scope preflight documentation: identify intended branches/commits, verify merged ancestry and inspect the final release diff before tagging;
- retains the existing full-test, real-ngspice, version-contract and packaged-application verification paths; published 9.3.x tags are not moved.

### Engineering boundary

Smart Control is the guided system-definition workflow, not an unrestricted drag-and-drop simulator or AI hardware sign-off. Guided adapters currently support LLC FM voltage control and single-phase Totem-Pole PFC; other topology/plant-source placeholders remain reserved. Fc × PM Solution Map synthesis currently targets Tustin PI, not every controller family.

Several new physics capabilities are API/opt-in foundations: the default analysis and some GUI/PDF/Web consumers remain FHA-centric. Constant-current ZVS commutation, nonlinear device curves, winding AC loss, leakage and lumped thermal models retain their documented PARTIAL / APPROXIMATION / UNKNOWN / ESTIMATED status. A converged simulation or passing software regression does not establish hardware validation. See [LLC model validation](docs/LLC_MODEL_VALIDATION_REPORT.md).

## 9.3.1 — 2026-09-24

### Changed — Release packaging and documentation

- synchronized package metadata, runtime version, README badge and version regression to **9.3.1**;
- repackages the current `main` branch through the maintained Windows x64 / macOS Apple Silicon release workflow;
- carries the maintained GitHub Releases download path and the documented version-bump → CI tag → packaging process added after v9.3.0.

### Engineering boundary

This patch does not claim additional hardware validation or new power-stage algorithms beyond the current `main` branch. It publishes the current maintained source state with release/version metadata aligned.

## 9.3.0 — 2026-09-24

### Added — Guided System Design

- launcher entry **系统建模与设计 / Guided System Design** for LLC FM voltage-loop and single-phase Totem-Pole PFC;
- canonical guided control-system definition shared by GUI handoff and downstream engines;
- interactive **Fc–PM Solution Map** with constraint filtering before install into LLC / TTPL workspaces;
- automatic LLC full digital-loop build after guided design when applicable;
- localized Guided System Design strings (zh / en / ja / ko).

### Documentation / release

- README version badge aligned to **9.3.0**;
- binary download section pointing at GitHub Releases;
- maintained **[docs/RELEASE.md](docs/RELEASE.md)** describing the only supported publish path: bump `pyproject.toml` on `main` → CI creates `vX.Y.Z` → package → GitHub Release.

### Engineering boundary

Guided Design reuses existing LLC/PFC kernels; Solution Map install is fail-closed when constraints are not met. Topology placeholders outside LLC/TTPL remain roadmap-only.

## 9.2.3 — 2026-09-16

### Added — PFC Engineering Workspace V2

- explicit eight-stage single-phase TTPL engineering workflow from power-stage sizing through closed-loop verification;
- specification-driven `Lboost` and `Cbus` sizing, hold-up/ripple constraints and downstream parameter handoff;
- persistent PFC MOSFET user library with JSON import/export plus HF/slow-leg device/loss comparison;
- DC-bus capacitor-bank sizing, ESR/lifetime screening and semiconductor loss↔junction-temperature iteration;
- standalone AC Line / PF / THD and Switching / Zero Crossing engineering views consuming the maintained time-domain solver;
- frozen `PFCControlHandoff` exact-H(z) contract for current/voltage loops with no downstream Kp/Ti re-discretization;
- audited TTPL C99 export artifacts carrying the same normalized `b[]/a[]` coefficients used by analysis;
- four-switch TTPL shared-libngspice closed-loop co-simulation with line-polarity-aware gate scheduling;
- firmware-correlated float32 controller runtime including configured sensing poles, ADC quantization, digital filtering, timing, PI/PIF anti-windup and the eight-state TTPL zero-cross machine.

### Added — LLC / platform infrastructure

- LLC Primary/SR user MOSFET library with persistent JSON records and device comparison;
- evidence-driven `reference_designs/` contract and first `LLC_400V_53V_3kW` machine-readable evidence matrix;
- common project/provenance JSON schema plus executable provenance validator and regression tests;
- cross-workspace engineering-data catalog and device/magnetics evidence policy;
- MCP v2 Agent foundation (`power-design-mcp`) that wraps shared deterministic engineering kernels rather than duplicating equations;
- reproducible real Qt launcher screenshot capture script and CI screenshot artifact;
- packaged application `--self-test` that constructs all four workspaces offscreen and validates bundled-data provenance;
- release tag/package-version contract and dynamic release metadata;
- shared-ngspice circuit-simulation foundation for LLC and TTPL closed-loop verification;
- backend-neutral Circuit IR and deterministic netlist generation;
- batch ngspice ASCII RAW execution/parser;
- shared `libngspice` binding with external source callbacks and control/PWM event synchronization;
- standard waveform adapters for SPICE power/control traces;
- real-ngspice CI smoke workflow.

### Changed

- README/product positioning now presents Power Design Toolkit as an evidence-driven power-electronics CAE + digital-control platform rather than a single LLC calculator;
- PFC documentation now reflects the same engineering-workflow depth as the implemented TTPL code path;
- ngspice documentation now covers both LLC and TTPL shared-library closed-loop architectures;
- release CI runs the packaged executable instead of treating directory existence as a smoke test;
- repository-level target name/description/topics are source-controlled in `.github/REPOSITORY_SETTINGS.md` for application through GitHub repository settings.

### Fixed / validated

- exact-H(z) C99 export regression now uses a stable tuned PFC baseline without weakening the production stability gate;
- sampled-sense regression now respects finite analog front-end settling at the initial ADC instant;
- README Mermaid workflow syntax is GitHub-renderer compatible;
- full regression and real `libngspice` smoke paths are required before the release tag is created.

### Engineering boundary

The shared-ngspice power stages are switching-correlation models, not vendor semiconductor sign-off models. TTPL firmware execution is **firmware-correlated**, not C2000 instruction/register-level bit identity. Board-specific ADC rails/offsets, vendor nonlinear Coss/Qrr/Eon/Eoff surfaces, layout parasitics, complete startup/protection state machines and hardware validation remain separate evidence layers.

## 9.2.2 — 2026-09-15

### Added

- Simplified Chinese / English / Japanese / Korean desktop UI;
- localized in-application help and runtime UI strings;
- language-dependent CJK font stacks;
- i18n regression coverage for workspace UI/help strings and language persistence.

## 9.2.1 — 2026-09-15

### Added

- application-wide Help/F1 system for all four workspaces;
- implementation notes, model boundaries and known-limit sections inside the application;
- contact/support information and documentation links.

### Documentation

- formalized descriptions of FHA/HB/TD, mixed-domain digital loop analysis, sampling/timing separation, discretization, C99 DF2T/SOS, FRA de-embedding/model fitting and Auto Design.

## 9.2.0 — 2026-09-15

### Added — FRA Loop Designer

- Bode100 CSV, SIMPLIS TXT and Generic frequency/gain/phase import;
- explicit Plant TS vs Complete Loop TS semantics;
- existing-controller de-embedding and Equivalent Plant reconstruction;
- Quick Tune and New Structure controller workflows;
- target-Fc/PM Auto Design with robustness checks/fallback;
- low-order rational model identification with fit confidence;
- identified-plant × controller loop analysis;
- Bode, all-crossover PM/GM, S/T, Ms/Mt and model-derived step gating;
- exact H(z) / C99 export;
- shared controller catalogue alignment with Control Tools.

### Fixed / validated

- str-Enum GUI data handling in Complete Loop import;
- LEAD/LAG/1P1Z/Modified-PI parameter mapping;
- Type-II/III pole mapping;
- unified step authorization based on model confidence, loop status and measurement-band coverage;
- deeper FRA regression for multiple phase turns/crossovers and real Bode100-format fixtures.

## 9.1.0 — 2026-09-09

### Added

- LLC formula PDF worksheet with formulas, substituted numbers, units and model boundaries;
- versioned engineering project JSON with input and result/source metadata;
- improved SemVer update checking;
- report/project/GUI regression coverage.

## 9.0 — Digital control baseline

### Architecture

- promoted Control Tools exact H(z) to a first-class controller source;
- linked exact discrete coefficients into LLC loop analysis without PI/PID re-fit;
- consolidated sensing/ADC, FM/PWM, timing, stability and C99 coefficient semantics.

## 8.x — LLC multi-fidelity architecture

### Added

- common LLC analysis request/result contracts;
- FHA / nonlinear multi-harmonic HB / switched time-domain comparison;
- Golden/reference waveform and diagnostics structure;
- DCM/rectifier/SR timing/loss extensions;
- 2-phase and 3-phase interleaved LLC analysis;
- expanded magnetic/device loss and parasitic modelling.

## 7.x — Workspaces, PFC/Vienna and code generation

### Added

- independent LLC/PFC workspaces and later shared Control Tools workflow;
- three-phase Vienna PFC analysis;
- detailed TTPL/Vienna sensing/Bode/AC-cycle/switching views;
- PFC inductor design;
- LLC transformer design workflow;
- portable C99 `float32_t` controller generation;
- desktop UI restructuring, theme/update mechanisms and engineering waveform tools.

## Earlier history

Earlier iterations established the original LLC design workflow, Bode cursors, basic digital-control visualization and desktop packaging. Exact per-commit history remains available in Git.
