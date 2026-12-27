#!/usr/bin/python
# Copyright (c) 2026 VEXXHOST, Inc.
#
# This module is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This software is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this software.  If not, see <http://www.gnu.org/licenses/>.
from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = '''
---
module: install_galaxy_sibling_collections
short_description: Install checked-out Galaxy collection siblings
author:
  - VEXXHOST, Inc.
description:
  - Finds Ansible collections checked out by Zuul that satisfy Galaxy
    dependencies declared in C(galaxy.yml) (C(dependencies:)) and/or
    C(requirements.yml) (C(collections:)) for the project under test and
    installs those sibling collections into the local Galaxy collection path.
  - For ordinary required projects, this module follows Galaxy resolution
    behavior by selecting the highest local release tag that satisfies the
    dependency version spec.
  - For projects in the current buildset, including C(Depends-On) projects,
    this module installs the Zuul-provided speculative checkout directly.
  - Optionally symlinks the project checkout itself into
    C(<collections_path>/ansible_collections/<namespace>/<name>) when
    C(galaxy.yml) exists so C(ansible-lint --offline) can resolve it without
    installing from disk.
options:
  project_dir:
    description:
      - Directory for the project under test.
    required: true
    type: path
  workspace_dir:
    description:
      - Directory relative Zuul checkout paths are rooted under.
    required: true
    type: path
  projects:
    description:
      - Zuul project dictionaries from C(zuul.projects).
    required: true
    type: list
    elements: dict
  build_refs:
    description:
      - Current Zuul build refs/items. Projects in this list are kept at their
        speculative checkout instead of being checked out to a release tag.
    type: list
    default: []
  collections_path:
    description:
      - Collection installation path passed to C(ansible-galaxy collection
        install --collections-path).
    required: true
    type: path
  executable:
    description:
      - Executable used to run C(ansible-galaxy) when auto-detecting.
    type: str
    default: uv
  galaxy_command:
    description:
      - Optional command prefix used to invoke C(ansible-galaxy), e.g.
        C(["uvx", "--from", "ansible-core", "ansible-galaxy"]). When empty,
        automatically uses C([executable, "run", "ansible-galaxy"]) if the
        project's C(.venv) or C(pyproject.toml) provides Ansible, and otherwise
        falls back to C(["uvx", "--from", "ansible-core", "ansible-galaxy"]).
    type: list
    elements: str
    default: []
  link_project_collection:
    description:
      - When C(true) and C(galaxy.yml) exists in C(project_dir), symlink
        C(project_dir) into
        C(<collections_path>/ansible_collections/<namespace>/<name>).
    type: bool
    default: false
'''

EXAMPLES = '''
- name: Install Ansible collection siblings
  install_galaxy_sibling_collections:
    project_dir: "{{ zuul.project.src_dir }}"
    workspace_dir: "{{ ansible_user_dir }}"
    projects: "{{ zuul.projects.values() | list }}"
    build_refs: "{{ zuul.get('build_refs', []) + zuul.get('items', []) }}"
    collections_path: "{{ ansible_user_dir }}/.ansible/collections"
'''

RETURN = '''
installed:
  description: Collections installed from local sibling checkouts.
  returned: always
  type: list
  elements: dict
checkouts:
  description: Release tag checkouts performed before installation.
  returned: always
  type: list
  elements: dict
missing_collections:
  description: >-
    Direct collection dependencies declared in the target project's own
    C(galaxy.yml) or C(requirements.yml) that were not satisfied by a
    checked-out sibling. Transitive dependencies declared only by sibling
    collections are excluded.
  returned: always
  type: list
  elements: str
all_dependencies_satisfied:
  description: >-
    Whether every direct collection dependency declared by the target project
    was satisfied by a checked-out sibling. True when the project declares no
    collection dependencies.
  returned: always
  type: bool
galaxy_command:
  description: Effective command prefix used to invoke C(ansible-galaxy).
  returned: always
  type: list
  elements: str
project_collection_link:
  description: Path to the project collection symlink when created or verified.
  returned: always
  type: str
log:
  description: Human-readable operation log.
  returned: always
  type: list
  elements: str
'''

import os
import re
import shutil
import traceback

import yaml

try:
    import tomllib
except ImportError:
    tomllib = None

from ansible.module_utils.basic import AnsibleModule


VERSION_RE = re.compile(r'^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$')
VERSION_PARTS_RE = re.compile(
    r'^(\d+)\.(\d+)\.(\d+)(?:[-+]([0-9A-Za-z.-]+))?$')
ANSIBLE_PROVIDER_PACKAGES = frozenset(
    ('ansible', 'ansible-core', 'ansible-base', 'molecule'))
DEP_NAME_RE = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)')
VALID_COLLECTION_PART_RE = re.compile(r'^[A-Za-z0-9_]+$')


def abs_path(path, workspace_dir):
    if not path:
        return path
    if os.path.isabs(path):
        return path
    return os.path.abspath(os.path.join(workspace_dir, path))


def normalize_package_name(name):
    return name.strip().lower().replace('_', '-')


def requirement_package_name(spec):
    if not isinstance(spec, str):
        return None
    match = DEP_NAME_RE.match(spec)
    if not match:
        return None
    return normalize_package_name(match.group(1))


def load_pyproject_toml(path):
    pyproject_path = os.path.join(path, 'pyproject.toml')
    if not os.path.isfile(pyproject_path):
        return None

    with open(pyproject_path, 'rb') as pyproject_file:
        if tomllib is not None:
            data = tomllib.load(pyproject_file)
            return data if isinstance(data, dict) else None
        raw = pyproject_file.read().decode('utf-8', errors='replace')

    return parse_pyproject_fallback(raw)


def parse_pyproject_fallback(text):
    """Minimal fallback parser for Python < 3.11 without tomllib."""
    section = None
    in_list_key = None
    result = {
        'project': {'dependencies': []},
        'dependency-groups': {},
        'tool': {'poetry': {'dependencies': {}, 'group': {'dev': {'dependencies': {}}}}},
    }

    for raw_line in text.splitlines():
        line = raw_line.split('#', 1)[0].strip()
        if not line:
            continue
        if line.startswith('[') and line.endswith(']'):
            section = line[1:-1].strip()
            in_list_key = None
            continue

        if section == 'project':
            if line.startswith('dependencies') and '=' in line:
                in_list_key = 'dependencies'
                rhs = line.split('=', 1)[1].strip()
                if rhs.startswith('['):
                    result['project']['dependencies'].extend(
                        re.findall(r'["\']([^"\']+)["\']', rhs))
                    if ']' in rhs:
                        in_list_key = None
            elif in_list_key == 'dependencies':
                result['project']['dependencies'].extend(
                    re.findall(r'["\']([^"\']+)["\']', line))
                if ']' in line:
                    in_list_key = None
        elif section == 'dependency-groups':
            if '=' in line and in_list_key is None:
                key, rhs = line.split('=', 1)
                group = key.strip().strip('"\'')
                group_deps = result['dependency-groups'].setdefault(group, [])
                if rhs.strip().startswith('['):
                    group_deps.extend(re.findall(r'["\']([^"\']+)["\']', rhs))
                    if ']' not in rhs:
                        in_list_key = group
            elif in_list_key is not None:
                result['dependency-groups'][in_list_key].extend(
                    re.findall(r'["\']([^"\']+)["\']', line))
                if ']' in line:
                    in_list_key = None
        elif section == 'tool.poetry.dependencies' and '=' in line:
            key = line.split('=', 1)[0].strip().strip('"\'')
            result['tool']['poetry']['dependencies'][key] = True
        elif section == 'tool.poetry.group.dev.dependencies' and '=' in line:
            key = line.split('=', 1)[0].strip().strip('"\'')
            result['tool']['poetry']['group']['dev']['dependencies'][key] = True

    return result


def project_provides_ansible_galaxy(project_dir):
    venv_galaxy = os.path.join(project_dir, '.venv', 'bin', 'ansible-galaxy')
    if os.path.isfile(venv_galaxy) and os.access(venv_galaxy, os.X_OK):
        return True, 'found .venv/bin/ansible-galaxy'

    data = load_pyproject_toml(project_dir)
    if not data:
        return False, 'no pyproject.toml or project venv providing ansible-galaxy'

    project = data.get('project') or {}
    if isinstance(project, dict):
        for entry in project.get('dependencies') or []:
            pkg = requirement_package_name(entry)
            if pkg in ANSIBLE_PROVIDER_PACKAGES:
                return True, 'pyproject.toml [project].dependencies provides {0}'.format(pkg)

    tool = data.get('tool') or {}
    uv_cfg = tool.get('uv') if isinstance(tool, dict) else None
    default_groups = None
    if isinstance(uv_cfg, dict) and isinstance(uv_cfg.get('default-groups'), list):
        default_groups = uv_cfg['default-groups']
    if default_groups is None:
        default_groups = ['dev']

    dep_groups = data.get('dependency-groups') or {}
    if isinstance(dep_groups, dict):
        for group_name in default_groups:
            entries = dep_groups.get(group_name)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                pkg = requirement_package_name(entry)
                if pkg in ANSIBLE_PROVIDER_PACKAGES:
                    return True, 'pyproject.toml [dependency-groups].{0} provides {1}'.format(
                        group_name, pkg)

    poetry = tool.get('poetry') if isinstance(tool, dict) else None
    if isinstance(poetry, dict):
        poetry_deps = poetry.get('dependencies') or {}
        if isinstance(poetry_deps, dict):
            for key in poetry_deps:
                pkg = normalize_package_name(key)
                if pkg in ANSIBLE_PROVIDER_PACKAGES:
                    return True, 'pyproject.toml [tool.poetry.dependencies] provides {0}'.format(pkg)
        poetry_dev = ((poetry.get('group') or {}).get('dev') or {}).get('dependencies') or {}
        if isinstance(poetry_dev, dict):
            for key in poetry_dev:
                pkg = normalize_package_name(key)
                if pkg in ANSIBLE_PROVIDER_PACKAGES:
                    return True, 'pyproject.toml [tool.poetry.group.dev.dependencies] provides {0}'.format(pkg)

    return False, 'pyproject.toml does not declare Ansible in default dependencies'


def detect_galaxy_command(project_dir, executable, galaxy_command, log):
    if galaxy_command:
        cmd = list(galaxy_command)
        log.append('Using explicit galaxy_command: {0}'.format(' '.join(cmd)))
        return cmd

    provides, reason = project_provides_ansible_galaxy(project_dir)
    if provides:
        cmd = [executable, 'run', 'ansible-galaxy']
        log.append('Auto-detected galaxy_command ({0}): {1}'.format(
            reason, ' '.join(cmd)))
        return cmd

    if executable == 'uv':
        cmd = ['uvx', '--from', 'ansible-core', 'ansible-galaxy']
    elif os.path.basename(executable) == 'uv':
        sibling_uvx = os.path.join(os.path.dirname(executable), 'uvx')
        if os.path.isfile(sibling_uvx) and os.access(sibling_uvx, os.X_OK):
            cmd = [sibling_uvx, '--from', 'ansible-core', 'ansible-galaxy']
        else:
            cmd = [executable, 'tool', 'run', '--from', 'ansible-core', 'ansible-galaxy']
    else:
        cmd = [executable, 'tool', 'run', '--from', 'ansible-core', 'ansible-galaxy']

    log.append('Auto-detected galaxy_command ({0}): {1}'.format(
        reason, ' '.join(cmd)))
    return cmd


def load_galaxy(path):
    galaxy_path = os.path.join(path, 'galaxy.yml')
    if not os.path.exists(galaxy_path):
        return None
    with open(galaxy_path, 'r') as galaxy_file:
        data = yaml.safe_load(galaxy_file) or {}
    if not isinstance(data, dict):
        return None
    return data


def load_requirements_dependencies(path):
    requirements_path = os.path.join(path, 'requirements.yml')
    if not os.path.exists(requirements_path):
        return {}
    with open(requirements_path, 'r') as requirements_file:
        data = yaml.safe_load(requirements_file) or {}
    if not isinstance(data, dict):
        return {}
    collections = data.get('collections') or []
    if not isinstance(collections, list):
        return {}
    dependencies = {}
    for entry in collections:
        if isinstance(entry, str):
            dependencies[entry] = '*'
        elif isinstance(entry, dict) and entry.get('name'):
            dependencies[entry['name']] = entry.get('version') or '*'
    return dependencies


def load_galaxy_at_ref(module, path, ref, log):
    rc, out, err = module.run_command(
        ['git', 'show', '{ref}:galaxy.yml'.format(ref=ref)],
        cwd=path,
    )
    if rc:
        module.fail_json(
            msg='Unable to read galaxy.yml from {ref} in {path}'.format(
                ref=ref,
                path=path,
            ),
            rc=rc,
            stdout=out,
            stderr=err,
            log=log,
        )

    data = yaml.safe_load(out) or {}
    if not isinstance(data, dict):
        module.fail_json(
            msg='Invalid galaxy.yml from {ref} in {path}'.format(
                ref=ref,
                path=path,
            ),
            log=log,
        )
    return data


def collection_name(galaxy):
    namespace = galaxy.get('namespace')
    name = galaxy.get('name')
    if not namespace or not name:
        return None
    return '{namespace}.{name}'.format(namespace=namespace, name=name)


def dependency_items(galaxy):
    dependencies = galaxy.get('dependencies') or {}
    if not isinstance(dependencies, dict):
        return []
    return list(dependencies.items())


def project_names(project):
    names = set()
    if isinstance(project, str):
        names.add(project)
        return names
    if not isinstance(project, dict):
        return names

    for key in ('canonical_name', 'name'):
        value = project.get(key)
        if value:
            names.add(value)
    return names


def build_ref_project_names(build_refs):
    names = set()
    for item in build_refs:
        if isinstance(item, dict) and 'project' in item:
            names.update(project_names(item.get('project')))
        else:
            names.update(project_names(item))
    return names


def project_in_build_refs(project, build_names):
    return bool(project_names(project) & build_names)


def collect_collection_projects(projects, project_dir, workspace_dir,
                                build_names, log):
    collection_projects = {}

    for project in projects:
        if not isinstance(project, dict):
            continue

        src_dir = project.get('src_dir')
        if not src_dir:
            continue

        src_path = abs_path(src_dir, workspace_dir)
        if os.path.abspath(src_path) == os.path.abspath(project_dir):
            continue

        galaxy = load_galaxy(src_path)
        if not galaxy:
            continue

        name = collection_name(galaxy)
        if not name:
            log.append('Skipping {path}: no collection name'.format(
                path=src_path))
            continue

        collection_projects[name] = {
            'name': name,
            'path': src_path,
            'project': project,
            'in_build_refs': project_in_build_refs(project, build_names),
        }
        log.append('Sibling collection {name} at {path}'.format(
            name=name,
            path=src_path,
        ))

    return collection_projects


def normalize_spec(spec):
    if spec is None:
        return '*'
    spec = str(spec).strip()
    if not spec:
        return '*'
    parts = [part.strip().replace(' ', '') for part in spec.split(',')]
    parts = [part for part in parts if part]
    return ','.join(parts) or '*'


def combined_spec(specs):
    normalized = [normalize_spec(spec) for spec in specs]
    normalized = [spec for spec in normalized if spec != '*']
    return ','.join(normalized) or '*'


def version_from_tag(tag):
    name = tag.rsplit('/', 1)[-1]
    if name.startswith('v') and len(name) > 1 and name[1].isdigit():
        name = name[1:]
    if not VERSION_RE.match(name):
        return None
    return name


def version_sort_key(version):
    match = VERSION_PARTS_RE.match(version)
    if not match:
        return (0, 0, 0, 0, '')

    suffix = match.group(4) or ''
    # Stable releases sort after pre-release variants for the same numeric
    # version.
    stable = 1 if not suffix else 0
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        stable,
        suffix,
    )


def compare_versions(left, right):
    left_key = version_sort_key(left)
    right_key = version_sort_key(right)
    if left_key == right_key:
        return 0
    return 1 if left_key > right_key else -1


def meets_version_requirement(version, requirement):
    requirement = normalize_spec(requirement)
    if requirement == '*':
        return True

    operators = ('!=', '==', '>=', '<=', '>', '<', '=')
    for part in requirement.split(','):
        if not part or part == '*':
            continue

        op = None
        wanted = part
        for candidate in operators:
            if part.startswith(candidate):
                op = candidate
                wanted = part[len(candidate):]
                break
        if op is None:
            op = '=='

        if wanted == '*':
            continue

        cmp_result = compare_versions(version, wanted)
        if op in ('==', '=') and cmp_result != 0:
            return False
        if op == '!=' and cmp_result == 0:
            return False
        if op == '>=' and cmp_result < 0:
            return False
        if op == '>' and cmp_result <= 0:
            return False
        if op == '<=' and cmp_result > 0:
            return False
        if op == '<' and cmp_result >= 0:
            return False

    return True


def list_release_tags(module, source, log):
    rc, out, err = module.run_command(
        ['git', 'tag', '--list'],
        cwd=source['path'],
    )
    if rc:
        module.fail_json(
            msg='Unable to list tags for {name}'.format(
                name=source['name']),
            rc=rc,
            stdout=out,
            stderr=err,
            log=log,
        )

    releases = []
    for tag in out.splitlines():
        version = version_from_tag(tag)
        if version is None:
            continue
        releases.append({
            'tag': tag,
            'version': version,
        })
    return releases


def select_release(module, source, specs, log):
    requirement = combined_spec(specs)
    matches = []
    for release in list_release_tags(module, source, log):
        try:
            if meets_version_requirement(release['version'], requirement):
                matches.append(release)
        except Exception as exc:
            log.append(
                'Skipping {name} tag {tag}: {exc}'.format(
                    name=source['name'],
                    tag=release['tag'],
                    exc=exc,
                ))

    if not matches:
        module.fail_json(
            msg='No local release tag for {name} satisfies {spec}'.format(
                name=source['name'],
                spec=requirement,
            ),
            log=log,
        )

    return sorted(matches, key=lambda item: version_sort_key(item['version']))[-1]


def resolve_sibling_collections(module, root_galaxy, collection_projects,
                                log):
    requirements = {}
    queue = []
    resolutions = {}

    def add_requirement(name, spec, is_direct=False):
        if name not in collection_projects:
            if is_direct:
                log.append('Skipping {name}: no checked-out sibling'.format(
                    name=name))
            else:
                log.append(
                    'Skipping transitive dependency {name}: no checked-out sibling'.format(
                        name=name))
            return
        spec = normalize_spec(spec)
        specs = requirements.setdefault(name, [])
        if spec not in specs:
            specs.append(spec)
            queue.append(name)

    for dependency, spec in dependency_items(root_galaxy):
        add_requirement(dependency, spec, is_direct=True)

    while queue:
        name = queue.pop(0)
        source = collection_projects[name]
        specs = list(requirements[name])

        if source['in_build_refs']:
            galaxy = load_galaxy(source['path'])
            if not galaxy:
                module.fail_json(
                    msg='Missing galaxy.yml for {name}'.format(name=name),
                    log=log,
                )
            release = {
                'tag': None,
                'version': galaxy.get('version'),
            }
            log.append(
                'Keeping {name} at speculative checkout'.format(name=name))
        else:
            release = select_release(module, source, specs, log)
            galaxy = load_galaxy_at_ref(module, source['path'],
                                        release['tag'], log)
            log.append(
                'Resolved {name} to {tag} for {spec}'.format(
                    name=name,
                    tag=release['tag'],
                    spec=combined_spec(specs),
                ))

        existing = resolutions.get(name)
        if existing and existing.get('tag') == release['tag']:
            existing['specs'] = specs
            continue

        resolutions[name] = {
            'name': name,
            'path': source['path'],
            'specs': specs,
            'tag': release['tag'],
            'version': release['version'],
            'in_build_refs': source['in_build_refs'],
        }

        for dependency, spec in dependency_items(galaxy):
            add_requirement(dependency, spec, is_direct=False)

    return resolutions


def run_command(module, args, cwd, log):
    rc, out, err = module.run_command(args, cwd=cwd)
    command = ' '.join(args)
    log.append('Running: {command}'.format(command=command))
    if out:
        log.extend(out.splitlines())
    if err:
        log.extend(err.splitlines())
    if rc:
        module.fail_json(
            msg='Command failed: {command}'.format(command=command),
            rc=rc,
            stdout=out,
            stderr=err,
            log=log,
        )
    return out


def git_head(module, path):
    rc, out, err = module.run_command(
        ['git', 'rev-parse', 'HEAD'],
        cwd=path,
    )
    if rc:
        module.fail_json(
            msg='Unable to read git HEAD in {path}'.format(path=path),
            rc=rc,
            stdout=out,
            stderr=err,
        )
    return out.strip()


def checkout_release(module, resolution, log):
    before = git_head(module, resolution['path'])
    rc, out, err = module.run_command(
        ['git', 'checkout', '--quiet', resolution['tag']],
        cwd=resolution['path'],
    )
    if rc:
        module.fail_json(
            msg='Unable to check out {name} to {tag}'.format(
                name=resolution['name'],
                tag=resolution['tag'],
            ),
            rc=rc,
            stdout=out,
            stderr=err,
            log=log,
        )

    after = git_head(module, resolution['path'])
    log.append('Checked out {name} to {tag}'.format(
        name=resolution['name'],
        tag=resolution['tag'],
    ))
    return before != after


def install_collections(module, resolutions, project_dir, collections_path,
                        base_cmd, log):
    installed = []
    checkouts = []
    changed = False

    for name in sorted(resolutions):
        resolution = resolutions[name]
        installed.append({
            'name': name,
            'path': resolution['path'],
            'spec': combined_spec(resolution['specs']),
            'tag': resolution['tag'],
            'version': resolution['version'],
            'in_build_refs': resolution['in_build_refs'],
        })

        if module.check_mode:
            continue

        if resolution['tag'] is not None:
            checkout_changed = checkout_release(module, resolution, log)
            checkouts.append({
                'name': name,
                'path': resolution['path'],
                'tag': resolution['tag'],
                'changed': checkout_changed,
            })
            changed = changed or checkout_changed

        args = list(base_cmd) + [
            'collection',
            'install',
            '--force',
            '--no-deps',
            '--collections-path',
            collections_path,
            resolution['path'],
        ]
        run_command(module, args, project_dir, log)
        changed = True

    return changed, installed, checkouts


def ensure_project_collection_link(module, root_galaxy, project_dir,
                                   collections_path, log):
    namespace = root_galaxy.get('namespace')
    name = root_galaxy.get('name')
    if not namespace or not name:
        return False, None

    if (not VALID_COLLECTION_PART_RE.match(str(namespace))
            or not VALID_COLLECTION_PART_RE.match(str(name))):
        module.fail_json(
            msg='Invalid collection namespace/name in galaxy.yml: {0}.{1}'.format(
                namespace, name),
            log=log,
        )

    dest_dir = os.path.join(
        collections_path,
        'ansible_collections',
        str(namespace),
    )
    dest_path = os.path.join(dest_dir, str(name))
    target = os.path.abspath(project_dir)

    if os.path.islink(dest_path) and os.readlink(dest_path) == target:
        log.append('Project collection already linked: {0} -> {1}'.format(
            dest_path, target))
        return False, dest_path

    if module.check_mode:
        log.append('Would link project collection: {0} -> {1}'.format(
            dest_path, target))
        return True, dest_path

    os.makedirs(dest_dir, exist_ok=True)
    if os.path.islink(dest_path) or os.path.isfile(dest_path):
        os.unlink(dest_path)
    elif os.path.isdir(dest_path):
        shutil.rmtree(dest_path)

    os.symlink(target, dest_path)
    log.append('Linked project collection: {0} -> {1}'.format(
        dest_path, target))
    return True, dest_path


def main():
    module = AnsibleModule(
        argument_spec=dict(
            project_dir=dict(required=True, type='path'),
            workspace_dir=dict(required=True, type='path'),
            projects=dict(required=True, type='list', elements='dict'),
            build_refs=dict(type='list', default=[]),
            collections_path=dict(required=True, type='path'),
            executable=dict(type='str', default='uv'),
            galaxy_command=dict(type='list', elements='str', default=[]),
            link_project_collection=dict(type='bool', default=False),
        ),
        supports_check_mode=True,
    )

    log = []
    workspace_dir = module.params['workspace_dir']
    project_dir = abs_path(module.params['project_dir'], workspace_dir)
    collections_path = abs_path(
        module.params['collections_path'],
        workspace_dir,
    )
    executable = module.params['executable']
    galaxy_command = module.params['galaxy_command']
    link_project = module.params['link_project_collection']

    try:
        root_galaxy = load_galaxy(project_dir)
        req_deps = load_requirements_dependencies(project_dir)
        if not root_galaxy and not req_deps:
            module.exit_json(
                changed=False,
                msg='No galaxy.yml or requirements.yml collections, no action needed.',
                installed=[],
                checkouts=[],
                missing_collections=[],
                all_dependencies_satisfied=True,
                galaxy_command=[],
                project_collection_link=None,
                log=log,
            )

        direct_deps = dict(req_deps)
        if root_galaxy:
            direct_deps.update(dict(dependency_items(root_galaxy)))

        merged_galaxy = dict(root_galaxy or {})
        merged_galaxy['dependencies'] = direct_deps

        changed = False
        installed = []
        checkouts = []
        missing_collections = []
        effective_galaxy_command = []

        if direct_deps:
            build_names = build_ref_project_names(module.params['build_refs'])
            collection_projects = collect_collection_projects(
                module.params['projects'],
                project_dir,
                workspace_dir,
                build_names,
                log,
            )
            resolutions = resolve_sibling_collections(
                module,
                merged_galaxy,
                collection_projects,
                log,
            )
            missing_collections = sorted(
                name for name in direct_deps if name not in resolutions
            )

            if resolutions:
                effective_galaxy_command = detect_galaxy_command(
                    project_dir,
                    executable,
                    galaxy_command,
                    log,
                )
                install_changed, installed, checkouts = install_collections(
                    module,
                    resolutions,
                    project_dir,
                    collections_path,
                    effective_galaxy_command,
                    log,
                )
                changed = changed or install_changed

        project_collection_link = None
        if link_project and root_galaxy:
            link_changed, project_collection_link = ensure_project_collection_link(
                module,
                root_galaxy,
                project_dir,
                collections_path,
                log,
            )
            changed = changed or link_changed

        all_dependencies_satisfied = len(missing_collections) == 0
        msg = '\n'.join(log) or 'No sibling collections to install.'
        module.exit_json(
            changed=changed,
            msg=msg,
            installed=installed,
            checkouts=checkouts,
            missing_collections=missing_collections,
            all_dependencies_satisfied=all_dependencies_satisfied,
            galaxy_command=effective_galaxy_command,
            project_collection_link=project_collection_link,
            log=log,
        )
    except Exception as exc:
        tb = traceback.format_exc()
        log.append(str(exc))
        log.append(tb)
        module.fail_json(msg=str(exc), log=log)


if __name__ == '__main__':
    main()
