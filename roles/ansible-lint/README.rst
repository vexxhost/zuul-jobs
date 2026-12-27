Run ``ansible-lint`` using ``uvx``.

Assumes ``uv``/``uvx`` is installed (for example via ``setup-uv``). When
``ansible_lint_offline`` is ``true``, run
``install-galaxy-sibling-collections`` (with
``install_galaxy_sibling_collections_link_project: true``) beforehand so
collections resolve from ``ansible_lint_collections_path`` without contacting
``galaxy.ansible.com``.

**Role Variables**

.. zuul:rolevar:: zuul_work_dir
   :default: {{ zuul.project.src_dir }}

   Directory in which to run ``ansible-lint``.

.. zuul:rolevar:: ansible_lint_version
   :default: "25.6.1"

   Version of ``ansible-lint`` to install from PyPI via ``uvx``.  Updated
   automatically by Renovate.

.. zuul:rolevar:: ansible_core_version
   :default: "2.18.6"

   Version of ``ansible-core`` to pass to ``uvx --with``.  Set to an empty
   string to let ``ansible-lint`` resolve its own ``ansible-core`` dependency.
   Updated automatically by Renovate.

.. zuul:rolevar:: ansible_lint_offline
   :default: true
   :type: bool

   Pass ``--offline`` to ``ansible-lint`` so missing ``required-projects`` fail
   deterministically instead of calling ``galaxy.ansible.com``.

.. zuul:rolevar:: ansible_lint_args
   :default: []
   :type: list

   Extra command-line arguments appended to the ``ansible-lint`` invocation.

.. zuul:rolevar:: ansible_lint_collections_path
   :default: {{ ansible_user_dir }}/.ansible/collections

   Path exported as ``ANSIBLE_COLLECTIONS_PATH``.

.. zuul:rolevar:: ansible_lint_galaxy_command
   :default: []
   :type: list

   Optional command prefix passed to ``install-galaxy-sibling-collections``
   during ``pre-run``.
