# AGENTS.md

Upstream [`zuul/zuul-jobs`](https://opendev.org/zuul/zuul-jobs) is the golden
reference for jobs, playbooks, roles, variables, documentation, and tests in
this repository. Check how upstream structures an analogous job or role (for
example `golangci-lint`, `helm-lint`, `markdownlint`, `tox`, or `ensure-*`)
before adding new patterns here.

## Verified Conventions

- **Thin playbooks delegating to reusable roles**: Put execution logic in
  `roles/<name>/` and keep `playbooks/<job>/{pre,run}.yaml` minimal — typically
  just `hosts: all` and `roles:` (matching upstream `golangci-lint`,
  `markdownlint`, `tox`, and this repo's `rebasebot`).
- **Tool installation in `ensure-*` roles (or `setup-uv` in this repo)**:
  Upstream installs tools during `pre-run` with `ensure-*` roles. This repo
  uses `roles/setup-uv/` across `molecule`, `ansible-test`, and `ansible-lint`
  to provide `uv`/`uvx`.
- **Standard working directory variable**: Default
  `zuul_work_dir: "{{ zuul.project.src_dir }}"` in `roles/<name>/defaults/main.yaml`
  and pass it with `args: { chdir: "{{ zuul_work_dir }}" }`.
- **Defaults live in role `defaults/main.yaml`**: Put variable defaults and
  pinned tool versions in `roles/<name>/defaults/main.yaml` rather than
  duplicating them in `zuul.d/*.yaml`. Remember that Zuul executes `pre-run` and
  `run` as separate `ansible-playbook` invocations, so facts set in `pre-run`
  do not persist into `run`.
- **Documentation**:
  - Every role has `README.rst` using `**Role Variables**` with
    `.. zuul:rolevar::` (and `:default:` / `:type:` where helpful), plus
    `**Output Variables**` when the role exports facts.
  - Job definitions in `zuul.d/*.yaml` stay concise and document job-level
    variables with `.. zuul:jobvar::` when useful.
- **Colocated module unit tests**: Place Python unit tests for custom Ansible
  modules beside the module inside `roles/<name>/library/` (matching upstream
  `roles/tox/library/test_*.py` and
  `roles/golangci-lint/library/test_golangci_lint_parse_output.py`).
- **Keep tasks lean**: Avoid redundant runtime `assert`, `set_fact`, `stat`, or
  state-file choreography for misconfigurations that already fail
  deterministically in CI. Prefer FQCNs (`ansible.builtin.*`) for new tasks.
- **Pinned tool versions and Renovate**: Annotate pinned tool versions in
  `defaults/main.yaml` with `# renovate: datasource=... depName=...` and
  match them in `renovate.json` using `customManagers` (`customType: "regex"`,
  `managerFilePatterns`). Validate regex matches against the target file.
- **DCO sign-off**: Sign every commit with `git commit -s`.
