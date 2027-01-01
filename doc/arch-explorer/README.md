# VectorCGRA Interactive 2D Architecture Explorer

An AST-driven, zero-dependency 2D hierarchical architecture explorer and PR architecture diff generator for [VectorCGRA](https://github.com/tancheng/VectorCGRA).

## Highlights

- **Universal Zoom-In for Every Module**: Parses repository `*RTL.py` sources (plus local base/queue RTL classes) directly via Python's standard `ast` module—**no PyMTL3 or Verilator installation required**. External `pymtl3_net` and `pymtl3` components (such as `MeshNetworkCreditRTL`, `RingNetworkRTL`, `XbarRTL`) are included as navigable reference nodes built from imports and parent references (their external package sources are not parsed).
- **Live AST Schematics**: Auto-lays out each module's input ports, subcomponents (recursively zoomable via breadcrumb trail), FSM states, `@update` / `@update_ff` blocks, and real `//=` structural wires. Hover any port or subcomponent to isolate its connections; click any element to inspect details on demand.
- **Unified `doc/figures/` Integration**: Automatically links every `.svg` and `.png` diagram in `doc/figures/` to its corresponding RTL module(s), allowing instant toggling between the live AST schematic and curated PR figures.
- **Zero-Maintenance Extraction & Live Sync**:
  - Automatically recognizes built-in ports and any custom `*RecvIfc*` / `*SendIfc*` interfaces (e.g., `CreditRecvIfcRTL`, `CreditSendIfcRTL`), `connect(a, b)` wiring, and list-appended subcomponents.
  - Infers `L0`/`L1`/`L2`/`L3` levels for shared `noc/` and `mem/` modules directly from the instantiation hierarchy, and auto-links `doc/figures/*.svg` diagrams by scanning referenced RTL module names.
  - Resolves System Map subcomponents (such as `s.ctrl_ring`, NoC mesh, and accelerator nodes) dynamically from the extracted spec, and GitHub Actions (`.github/workflows/arch-explorer.yml`) automatically rebuilds and redeploys GitHub Pages on every push to `master`.
- **PR Architecture Diff (`--diff <git-ref>`)**: Computes structural RTL diffs (added/removed/modified modules, ports, parameters, subcomponents, `CMD_*`, `OPT_*`, `fu_map`, packets) directly via `git show` without modifying the working tree, with optional Markdown PR summary (`--markdown`).

## Usage

### Regenerate `arch_spec.json` and embed into standalone `index.html`

```bash
python3 doc/arch-explorer/extract_arch.py \
  --out doc/arch-explorer/arch_spec.json \
  --embed-html doc/arch-explorer/index.html
```

Then open `doc/arch-explorer/index.html` directly in any browser (no local server required) or publish `doc/` via GitHub Pages.

### Compute PR Architecture Diff against `origin/master`

```bash
python3 doc/arch-explorer/extract_arch.py \
  --diff origin/master \
  --out doc/arch-explorer/arch_spec.json \
  --embed-html doc/arch-explorer/index.html \
  --markdown /tmp/arch_diff.md
```
