Install checked-out Ansible Galaxy collection siblings for the project under
test.

Reads collection dependencies declared in ``galaxy.yml`` (``dependencies:``)
and/or ``requirements.yml`` (``collections:``), resolves checked-out Zuul
sibling collection projects (selecting the highest matching local release tag,
or keeping the speculative checkout for projects in the current buildset), and
installs them with ``--force --no-deps``.

When ``install_galaxy_sibling_collections_galaxy_command`` is empty, the role
automatically uses ``uv run ansible-galaxy`` when the project's ``.venv`` or
default dependencies in ``pyproject.toml`` provide Ansible, and otherwise falls
back to ``uvx --from ansible-core ansible-galaxy``.

**Role Variables**

.. zuul:rolevar:: install_galaxy_sibling_collections_project_dir
   :default: {{ zuul.project.src_dir }}

   Directory for the project under test.

.. zuul:rolevar:: install_galaxy_sibling_collections_workspace_dir
   :default: {{ ansible_user_dir }}

   Directory relative Zuul checkout paths are rooted under.

.. zuul:rolevar:: install_galaxy_sibling_collections_projects
   :default: {{ (zuul.projects | default({})).values() | list }}

   Zuul project dictionaries from ``zuul.projects``.

.. zuul:rolevar:: install_galaxy_sibling_collections_build_refs
   :default: {{ zuul.get('build_refs', zuul.get('buildset_refs', [])) + zuul.get('items', []) }}

   Current Zuul build refs/items. Projects in this list are kept at their
   speculative checkout instead of being checked out to a release tag.

.. zuul:rolevar:: install_galaxy_sibling_collections_collections_path
   :default: {{ ansible_user_dir }}/.ansible/collections

   Collection installation path passed to
   ``ansible-galaxy collection install --collections-path``.

.. zuul:rolevar:: install_galaxy_sibling_collections_executable
   :default: uv

   Executable used to run ``ansible-galaxy`` when auto-detecting.

.. zuul:rolevar:: install_galaxy_sibling_collections_galaxy_command
   :default: []

   Optional command prefix used to invoke ``ansible-galaxy``, for example
   ``["uvx", "--from", "ansible-core", "ansible-galaxy"]``.

.. zuul:rolevar:: install_galaxy_sibling_collections_link_project
   :default: false

   When ``true`` and ``galaxy.yml`` exists in
   ``install_galaxy_sibling_collections_project_dir``, symlink the project
   checkout into
   ``<collections_path>/ansible_collections/<namespace>/<name>``.

**Results**

The role registers ``install_galaxy_sibling_collections_result`` with the
module return values, including ``installed``, ``checkouts``,
``missing_collections``, ``all_dependencies_satisfied``, ``galaxy_command``
and ``project_collection_link``. Only direct dependencies declared in the
target project's own ``galaxy.yml`` or ``requirements.yml`` affect
``missing_collections`` and ``all_dependencies_satisfied``.
