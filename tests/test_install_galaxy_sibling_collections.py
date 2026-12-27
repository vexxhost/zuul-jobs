# Copyright (c) 2026 VEXXHOST, Inc.
# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
import os
import subprocess
import sys
import tempfile
import types
import unittest


MODULE_PATH = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        '..',
        'roles',
        'install-galaxy-sibling-collections',
        'library',
        'install_galaxy_sibling_collections.py',
    )
)


class _ExitJson(BaseException):
    def __init__(self, payload):
        super().__init__(payload.get('msg', ''))
        self.payload = payload


class _FailJson(BaseException):
    def __init__(self, payload):
        super().__init__(payload.get('msg', ''))
        self.payload = payload


class _FakeAnsibleModule:
    def __init__(self, params, check_mode=False):
        self.params = params
        self.check_mode = check_mode

    def run_command(self, args, cwd=None):
        proc = subprocess.run(
            args,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def exit_json(self, **kwargs):
        raise _ExitJson(kwargs)

    def fail_json(self, **kwargs):
        raise _FailJson(kwargs)


def _load_module():
    if 'ansible.module_utils.basic' not in sys.modules:
        ansible_mod = types.ModuleType('ansible')
        module_utils_mod = types.ModuleType('ansible.module_utils')
        basic_mod = types.ModuleType('ansible.module_utils.basic')
        basic_mod.AnsibleModule = _FakeAnsibleModule
        sys.modules['ansible'] = ansible_mod
        sys.modules['ansible.module_utils'] = module_utils_mod
        sys.modules['ansible.module_utils.basic'] = basic_mod

    spec = importlib.util.spec_from_file_location(
        'install_galaxy_sibling_collections',
        MODULE_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo_dir, *args):
    subprocess.run(
        ['git', *args],
        cwd=repo_dir,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _init_collection_repo(path, namespace, name, version, dependencies=None,
                          tag=None, extra_commit_version=None):
    os.makedirs(path, exist_ok=True)
    _git(path, 'init', '-b', 'main')
    _git(path, 'config', 'user.email', 'test@example.com')
    _git(path, 'config', 'user.name', 'Test User')

    def write_galaxy(ver):
        deps_yaml = 'dependencies: {}\n'
        if dependencies:
            lines = ['dependencies:']
            for dep, spec in dependencies.items():
                lines.append(f'  {dep}: "{spec}"')
            deps_yaml = '\n'.join(lines) + '\n'
        with open(os.path.join(path, 'galaxy.yml'), 'w') as fh:
            fh.write(
                f'namespace: {namespace}\n'
                f'name: {name}\n'
                f'version: {ver}\n'
                f'{deps_yaml}'
            )

    write_galaxy(version)
    _git(path, 'add', 'galaxy.yml')
    _git(path, 'commit', '-m', f'release {version}')
    if tag:
        _git(path, 'tag', tag)

    if extra_commit_version:
        write_galaxy(extra_commit_version)
        _git(path, 'add', 'galaxy.yml')
        _git(path, 'commit', '-m', f'dev {extra_commit_version}')


class TestInstallGalaxySiblingCollections(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = self.tmpdir.name
        self.collections_path = os.path.join(self.workspace, '.ansible', 'collections')
        self.calls_log = os.path.join(self.workspace, 'galaxy_calls.log')

        self.fake_uv = os.path.join(self.workspace, 'bin', 'uv')
        self.fake_uvx = os.path.join(self.workspace, 'bin', 'uvx')
        os.makedirs(os.path.dirname(self.fake_uv), exist_ok=True)
        self._write_fake_tool(self.fake_uv, 'uv')
        self._write_fake_tool(self.fake_uvx, 'uvx')

    def _write_fake_tool(self, path, label):
        with open(path, 'w') as fh:
            fh.write(
                '#!/usr/bin/env python3\n'
                'import json, sys\n'
                f'with open({self.calls_log!r}, "a") as out:\n'
                f'    out.write(json.dumps({{"tool": {label!r}, "args": sys.argv[1:]}}) + "\\n")\n'
            )
        os.chmod(path, 0o755)

    def _read_calls(self):
        import json
        if not os.path.exists(self.calls_log):
            return []
        with open(self.calls_log, 'r') as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _run_module(self, params, check_mode=False):
        original_module = self.mod.AnsibleModule

        def factory(argument_spec, supports_check_mode=False):
            merged = {}
            for key, spec in argument_spec.items():
                if key in params:
                    merged[key] = params[key]
                elif 'default' in spec:
                    merged[key] = spec['default']
                else:
                    merged[key] = None
            return _FakeAnsibleModule(merged, check_mode=check_mode)

        self.mod.AnsibleModule = factory
        try:
            self.mod.main()
        except _ExitJson as exc:
            return exc.payload
        finally:
            self.mod.AnsibleModule = original_module
        self.fail('Module did not call exit_json')

    def test_non_ansible_repo_is_noop(self):
        project_dir = os.path.join(self.workspace, 'src', 'nova')
        os.makedirs(project_dir)

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })

        self.assertFalse(result['changed'])
        self.assertEqual(result['installed'], [])
        self.assertEqual(result['missing_collections'], [])
        self.assertTrue(result['all_dependencies_satisfied'])
        self.assertIsNone(result['project_collection_link'])
        self.assertEqual(self._read_calls(), [])

    def test_requirements_yml_ignores_missing_transitive_dep_and_uses_uvx(self):
        # Mirrors vexxhost/atmosphere-zuul-jobs: requirements.yml only, no
        # pyproject.toml, and community.general declares a transitive dep
        # that is not checked out as a sibling.
        project_dir = os.path.join(self.workspace, 'src', 'atmosphere-zuul-jobs')
        os.makedirs(project_dir)
        with open(os.path.join(project_dir, 'requirements.yml'), 'w') as fh:
            fh.write(
                '---\n'
                'collections:\n'
                '  - name: community.general\n'
            )

        sibling_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(
            sibling_dir,
            'community',
            'general',
            '11.4.9',
            dependencies={'community.library_inventory_filtering_v1': '>=1.0.0'},
            tag='11.4.9',
        )

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': sibling_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })

        self.assertTrue(result['changed'])
        self.assertEqual([item['name'] for item in result['installed']], ['community.general'])
        self.assertEqual(result['missing_collections'], [])
        self.assertTrue(result['all_dependencies_satisfied'])
        self.assertIsNone(result['project_collection_link'])
        self.assertEqual(
            result['galaxy_command'],
            [self.fake_uvx, '--from', 'ansible-core', 'ansible-galaxy'],
        )
        calls = self._read_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['tool'], 'uvx')
        self.assertIn('--no-deps', calls[0]['args'])
        self.assertIn(sibling_dir, calls[0]['args'])

    def test_galaxy_yml_with_pyproject_uses_uv_run_and_links_project(self):
        # Mirrors vexxhost/atmosphere: galaxy.yml + pyproject.toml with
        # ansible-core, sibling checked out, and project symlink requested.
        project_dir = os.path.join(self.workspace, 'src', 'atmosphere')
        _init_collection_repo(
            project_dir,
            'vexxhost',
            'atmosphere',
            '6.0.0',
            dependencies={'community.general': '>=11.0.0'},
        )
        with open(os.path.join(project_dir, 'pyproject.toml'), 'w') as fh:
            fh.write(
                '[project]\n'
                'name = "atmosphere"\n'
                'dependencies = [\n'
                '  "ansible-core>=2.16.0",\n'
                ']\n'
            )

        sibling_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(
            sibling_dir,
            'community',
            'general',
            '11.4.9',
            dependencies={'community.library_inventory_filtering_v1': '>=1.0.0'},
            tag='11.4.9',
            extra_commit_version='12.0.0',
        )

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': sibling_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })

        self.assertTrue(result['changed'])
        self.assertTrue(result['all_dependencies_satisfied'])
        self.assertEqual(result['missing_collections'], [])
        self.assertEqual(result['installed'][0]['tag'], '11.4.9')
        self.assertEqual(
            result['galaxy_command'],
            [self.fake_uv, 'run', 'ansible-galaxy'],
        )
        expected_link = os.path.join(
            self.collections_path, 'ansible_collections', 'vexxhost', 'atmosphere'
        )
        self.assertEqual(result['project_collection_link'], expected_link)
        self.assertTrue(os.path.islink(expected_link))
        self.assertEqual(os.readlink(expected_link), os.path.abspath(project_dir))

        calls = self._read_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['tool'], 'uv')
        self.assertEqual(calls[0]['args'][:2], ['run', 'ansible-galaxy'])

    def test_auto_fallback_reports_missing_direct_dependency(self):
        # Mirrors vexxhost/ansible-collection-ceph before required-projects are
        # configured: partial or missing siblings must report missing_collections
        # and all_dependencies_satisfied=False.
        project_dir = os.path.join(self.workspace, 'src', 'ansible-collection-ceph')
        _init_collection_repo(
            project_dir,
            'vexxhost',
            'ceph',
            '4.2.0',
            dependencies={
                'community.general': '>=4.5.0',
                'ansible.utils': '>=6.0.0',
                'vexxhost.containers': '>=1.1.1',
            },
        )
        sibling_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(
            sibling_dir,
            'community',
            'general',
            '11.4.9',
            tag='11.4.9',
        )

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': sibling_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })

        self.assertTrue(result['changed'])
        self.assertEqual([item['name'] for item in result['installed']], ['community.general'])
        self.assertEqual(
            result['missing_collections'],
            ['ansible.utils', 'vexxhost.containers'],
        )
        self.assertFalse(result['all_dependencies_satisfied'])

    def test_pyproject_without_ansible_falls_back_to_uvx(self):
        project_dir = os.path.join(self.workspace, 'src', 'mixed-repo')
        os.makedirs(project_dir)
        with open(os.path.join(project_dir, 'pyproject.toml'), 'w') as fh:
            fh.write(
                '[project]\n'
                'name = "mixed-repo"\n'
                'description = "Helpers for Ansible tooling"\n'
                'dependencies = ["pytest>=8.0", "ruff>=0.6"]\n'
            )
        with open(os.path.join(project_dir, 'requirements.yml'), 'w') as fh:
            fh.write('collections:\n  - community.general\n')

        sibling_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(sibling_dir, 'community', 'general', '10.0.0', tag='10.0.0')

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': sibling_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
        })

        self.assertEqual(
            result['galaxy_command'],
            [self.fake_uvx, '--from', 'ansible-core', 'ansible-galaxy'],
        )

    def test_explicit_galaxy_command_and_link_default_false(self):
        project_dir = os.path.join(self.workspace, 'src', 'my-col')
        _init_collection_repo(
            project_dir,
            'vexxhost',
            'demo',
            '1.0.0',
            dependencies={'community.general': '>=1.0.0'},
        )
        sibling_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(sibling_dir, 'community', 'general', '2.0.0', tag='2.0.0')

        custom_cmd = [self.fake_uv, 'run', '--frozen', 'ansible-galaxy']
        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': sibling_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'galaxy_command': custom_cmd,
            'link_project_collection': False,
        })

        self.assertEqual(result['galaxy_command'], custom_cmd)
        self.assertIsNone(result['project_collection_link'])
        expected_link = os.path.join(
            self.collections_path, 'ansible_collections', 'vexxhost', 'demo'
        )
        self.assertFalse(os.path.exists(expected_link))

    def test_speculative_checkout_in_build_refs(self):
        project_dir = os.path.join(self.workspace, 'src', 'atmosphere')
        _init_collection_repo(
            project_dir,
            'vexxhost',
            'atmosphere',
            '6.0.0',
            dependencies={'vexxhost.ceph': '>=4.0.0'},
        )
        sibling_dir = os.path.join(self.workspace, 'src', 'vexxhost.ceph')
        _init_collection_repo(
            sibling_dir,
            'vexxhost',
            'ceph',
            '4.0.0',
            tag='4.0.0',
            extra_commit_version='4.1.0',
        )

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'vexxhost/ansible-collection-ceph', 'src_dir': sibling_dir}],
            'build_refs': [{'project': {'name': 'vexxhost/ansible-collection-ceph'}}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
        })

        self.assertEqual(len(result['installed']), 1)
        self.assertIsNone(result['installed'][0]['tag'])
        self.assertEqual(result['installed'][0]['version'], '4.1.0')
        self.assertTrue(result['installed'][0]['in_build_refs'])

    def test_standalone_collection_without_deps_links_project(self):
        project_dir = os.path.join(self.workspace, 'src', 'standalone')
        _init_collection_repo(project_dir, 'vexxhost', 'standalone', '0.1.0')

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })

        self.assertTrue(result['changed'])
        self.assertEqual(result['installed'], [])
        self.assertEqual(result['missing_collections'], [])
        self.assertTrue(result['all_dependencies_satisfied'])
        expected_link = os.path.join(
            self.collections_path, 'ansible_collections', 'vexxhost', 'standalone'
        )
        self.assertEqual(result['project_collection_link'], expected_link)
        self.assertTrue(os.path.islink(expected_link))

        # Second run is idempotent.
        result_again = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
            'link_project_collection': True,
        })
        self.assertFalse(result_again['changed'])

    def test_venv_and_molecule_dependency_group_use_uv_run(self):
        # Project with .venv/bin/ansible-galaxy
        venv_project = os.path.join(self.workspace, 'src', 'with-venv')
        venv_bin = os.path.join(venv_project, '.venv', 'bin')
        os.makedirs(venv_bin)
        venv_galaxy = os.path.join(venv_bin, 'ansible-galaxy')
        with open(venv_galaxy, 'w') as fh:
            fh.write('#!/bin/sh\nexit 0\n')
        os.chmod(venv_galaxy, 0o755)
        provides, _ = self.mod.project_provides_ansible_galaxy(venv_project)
        self.assertTrue(provides)

        # Project with molecule in [dependency-groups].dev
        mol_project = os.path.join(self.workspace, 'src', 'with-molecule')
        os.makedirs(mol_project)
        with open(os.path.join(mol_project, 'pyproject.toml'), 'w') as fh:
            fh.write(
                '[project]\n'
                'name = "demo"\n'
                'dependencies = []\n'
                '[dependency-groups]\n'
                'dev = [{include-group = "lint"}, "molecule>=25.11.0"]\n'
                'lint = ["ruff"]\n'
            )
        provides, _ = self.mod.project_provides_ansible_galaxy(mol_project)
        self.assertTrue(provides)

    def test_galaxy_yml_overrides_requirements_yml_spec(self):
        project_dir = os.path.join(self.workspace, 'src', 'combined')
        _init_collection_repo(
            project_dir,
            'vexxhost',
            'combined',
            '1.0.0',
            dependencies={'community.general': '<2.0.0'},
        )
        with open(os.path.join(project_dir, 'requirements.yml'), 'w') as fh:
            fh.write(
                'collections:\n'
                '  - name: community.general\n'
                '    version: ">=1.0.0"\n'
                '  - name: ansible.posix\n'
            )
        cg_dir = os.path.join(self.workspace, 'src', 'community.general')
        _init_collection_repo(cg_dir, 'community', 'general', '1.5.0', tag='1.5.0')
        # Add a newer 2.0.0 tag to prove galaxy.yml (<2.0.0) wins.
        with open(os.path.join(cg_dir, 'galaxy.yml'), 'w') as fh:
            fh.write('namespace: community\nname: general\nversion: 2.0.0\ndependencies: {}\n')
        _git(cg_dir, 'add', 'galaxy.yml')
        _git(cg_dir, 'commit', '-m', 'release 2.0.0')
        _git(cg_dir, 'tag', '2.0.0')

        result = self._run_module({
            'project_dir': project_dir,
            'workspace_dir': self.workspace,
            'projects': [{'name': 'ansible-collections/community.general', 'src_dir': cg_dir}],
            'collections_path': self.collections_path,
            'executable': self.fake_uv,
        })

        self.assertEqual(result['installed'][0]['tag'], '1.5.0')
        self.assertEqual(result['missing_collections'], ['ansible.posix'])
        self.assertFalse(result['all_dependencies_satisfied'])

    def test_fallback_pyproject_parser_matches_tomllib(self):
        text = (
            '[project]\n'
            'name = "demo"\n'
            'dependencies = [\n'
            '  "ansible-core>=2.16.0",\n'
            ']\n'
            '[dependency-groups]\n'
            'dev = ["pytest>=8.0"]\n'
        )
        parsed = self.mod.parse_pyproject_fallback(text)
        self.assertEqual(parsed['project']['dependencies'], ['ansible-core>=2.16.0'])
        self.assertEqual(parsed['dependency-groups']['dev'], ['pytest>=8.0'])


if __name__ == '__main__':
    unittest.main()
