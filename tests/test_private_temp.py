import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from juart import _private_temp as private_temp

USER = "S-1-5-21-100-200-300-1001"
OTHER = "S-1-5-21-100-200-300-1002"
FULL = 0x001F01FF


@pytest.mark.parametrize(
    "owner", [USER, "S-1-5-18", "S-1-5-32-544", private_temp._TRUSTED_INSTALLER]
)
def test_windows_trusted_owners_and_principals(owner):
    aces = [(0, 3, FULL, sid) for sid in (USER, "S-1-5-18", "S-1-5-32-544")]
    private_temp._check_windows_acl(owner, aces, USER, private=True)
    private_temp._check_windows_acl(owner, aces, USER, private=False)


@pytest.mark.parametrize(
    "owner", [USER, "S-1-5-18", "S-1-5-32-544", private_temp._TRUSTED_INSTALLER]
)
@pytest.mark.parametrize("private", [False, True])
def test_windows_owner_rights_grants_only_to_verified_trusted_owner(owner, private):
    aces = [(0, 0, FULL, "S-1-3-4")]
    private_temp._check_windows_acl(owner, aces, USER, private=private)
    with pytest.raises(OSError, match="untrusted Windows owner"):
        private_temp._check_windows_acl(OTHER, aces, USER, private=private)
    with pytest.raises(OSError, match="not private|replaced"):
        private_temp._check_windows_acl(owner, aces + [(0, 0, FULL, OTHER)], USER, private=private)


@pytest.mark.parametrize("private", [False, True])
def test_windows_rejects_foreign_owner_and_null_dacl(private):
    with pytest.raises(OSError, match="owner"):
        private_temp._check_windows_acl(OTHER, [], USER, private=private)
    with pytest.raises(OSError, match="null"):
        private_temp._check_windows_acl(USER, None, USER, private=private)


@pytest.mark.parametrize("right", [0x10000, 0x40, 0x40000, 0x80000, 0x10000000])
def test_windows_ancestors_reject_each_foreign_replacement_right(right):
    with pytest.raises(OSError, match="replaced"):
        private_temp._check_windows_acl(USER, [(0, 0, right, OTHER)], USER, private=False)
    # Inherit-only rights do not authorize replacing this ancestor.
    private_temp._check_windows_acl(USER, [(0, 8, right, OTHER)], USER, private=False)


@pytest.mark.parametrize("mask", [0, 1, 2, 4, 0x20, 0x001200A9])
def test_windows_ancestors_allow_read_traverse_add_only(mask):
    private_temp._check_windows_acl(USER, [(0, 0, mask, OTHER)], USER, private=False)
    with pytest.raises(OSError, match="not private"):
        private_temp._check_windows_acl(USER, [(0, 0, mask, OTHER)], USER, private=True)


@pytest.mark.parametrize("flags", [0, 1, 2, 3, 8, 11, 16])
def test_windows_private_root_rejects_all_foreign_grants(flags):
    with pytest.raises(OSError, match="not private"):
        private_temp._check_windows_acl(USER, [(0, flags, 1, OTHER)], USER, private=True)


def test_windows_creator_owner_must_be_inherit_only():
    private_temp._check_windows_acl(USER, [(0, 11, FULL, "S-1-3-0")], USER, private=True)
    with pytest.raises(OSError, match="not private"):
        private_temp._check_windows_acl(USER, [(0, 3, FULL, "S-1-3-0")], USER, private=True)


@pytest.mark.parametrize("kind", [1, 6, 10, 12])
def test_windows_deny_does_not_grant_or_cancel_allow_authority(kind):
    deny = (kind, 0, FULL, OTHER)
    private_temp._check_windows_acl(USER, [deny], USER, private=True)
    with pytest.raises(OSError, match="replaced"):
        private_temp._check_windows_acl(USER, [deny, (0, 0, FULL, OTHER)], USER, private=False)


@pytest.mark.parametrize("kind", [2, 5, 9, 11, 255])
def test_windows_unknown_or_nonstandard_allow_types_fail_closed(kind):
    with pytest.raises(OSError, match="unsupported"):
        private_temp._check_windows_acl(USER, [(kind, 0, FULL, USER)], USER, private=True)


@pytest.mark.parametrize(
    "uid,mode,private,accepted",
    [
        (123, stat.S_IFDIR | 0o700, True, True),
        (0, stat.S_IFDIR | 0o700, True, False),
        (123, stat.S_IFDIR | 0o750, True, False),
        (123, stat.S_IFDIR | 0o777, False, False),
        (0, stat.S_IFDIR | 0o1777, False, True),
        (123, stat.S_IFDIR | 0o1770, False, True),
        (999, stat.S_IFDIR | 0o1777, False, False),
        (0, stat.S_IFDIR | 0o755, False, True),
        (123, stat.S_IFLNK | 0o700, True, False),
    ],
)
def test_posix_owner_sticky_and_leaf_permissions(uid, mode, private, accepted):
    path = SimpleNamespace(lstat=lambda: SimpleNamespace(st_uid=uid, st_mode=mode))
    if accepted:
        private_temp._check_posix(path, 123, private=private)
    else:
        with pytest.raises(OSError):
            private_temp._check_posix(path, 123, private=private)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory authority")
@pytest.mark.parametrize("selected", ["shared-root", "shared-ancestor"])
def test_posix_shared_nonsticky_root_or_ancestor_rejected_before_creation(
    monkeypatch, tmp_path, selected
):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    root = shared
    if selected == "shared-ancestor":
        root = shared / "private"
        root.mkdir(mode=0o700)
    monkeypatch.setattr(private_temp.tempfile, "gettempdir", lambda: str(root))

    def forbidden(**kwargs):
        pytest.fail("Unsafe root must be rejected before directory creation")

    monkeypatch.setattr(private_temp.tempfile, "TemporaryDirectory", forbidden)
    with pytest.raises(OSError, match="replaced"):
        private_temp.private_temporary_directory(prefix="test-private-")


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory authority")
def test_posix_sticky_root_preserves_private_leaf_and_explicit_cleanup(monkeypatch, tmp_path):
    root = tmp_path / "sticky"
    root.mkdir()
    root.chmod(0o1777)
    monkeypatch.setattr(private_temp.tempfile, "gettempdir", lambda: str(root))
    directory = private_temp.private_temporary_directory(prefix="test-private-")
    leaf = Path(directory.name)
    try:
        assert leaf.parent == root.resolve()
        assert stat.S_IMODE(leaf.stat().st_mode) == 0o700
        directory._finalizer()
        assert leaf.exists()
    finally:
        directory.cleanup()
    assert not leaf.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX private leaf modes")
def test_created_posix_leaf_is_verified_and_removed_on_validation_failure(monkeypatch, tmp_path):
    original = private_temp.tempfile.TemporaryDirectory
    created = []
    monkeypatch.setattr(private_temp.tempfile, "gettempdir", lambda: str(tmp_path))

    def create(**kwargs):
        directory = original(**kwargs)
        leaf = Path(directory.name)
        leaf.chmod(0o755)
        created.append(leaf)
        return directory

    monkeypatch.setattr(private_temp.tempfile, "TemporaryDirectory", create)
    with pytest.raises(OSError, match="not private"):
        private_temp.private_temporary_directory(prefix="test-private-")
    assert created and not created[0].exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink aliases")
def test_creation_uses_verified_canonical_root_not_replaceable_alias(monkeypatch, tmp_path):
    root, unrelated = tmp_path / "root", tmp_path / "unrelated"
    root.mkdir(mode=0o700)
    unrelated.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    monkeypatch.setattr(private_temp.tempfile, "gettempdir", lambda: str(alias))
    original = private_temp.tempfile.TemporaryDirectory

    def create(**kwargs):
        assert kwargs["dir"] == root.resolve()
        assert kwargs["delete"] is False
        alias.unlink()
        alias.symlink_to(unrelated, target_is_directory=True)
        return original(**kwargs)

    monkeypatch.setattr(private_temp.tempfile, "TemporaryDirectory", create)
    directory = private_temp.private_temporary_directory(prefix="test-private-")
    try:
        assert Path(directory.name).parent == root
    finally:
        directory.cleanup()


@pytest.mark.parametrize("fault", ["none", "owner", "ancestor", "inherit-only-root", "leaf"])
def test_windows_reader_checks_ancestors_root_and_created_leaf(monkeypatch, tmp_path, fault):
    root = tmp_path.resolve()
    calls = []
    trusted = [(0, 3, FULL, USER), (0, 3, FULL, "S-1-5-18")]

    def read(path):
        calls.append(path)
        if fault == "owner" and path == root:
            return OTHER, trusted
        if fault == "ancestor" and path == root.parent:
            return USER, [(0, 0, 0x40, OTHER)]
        if fault == "inherit-only-root" and path == root:
            return USER, [(0, 11, FULL, OTHER)]
        if fault == "leaf" and path.parent == root:
            return USER, [(0, 0, 1, OTHER)]
        return USER, trusted

    monkeypatch.setattr(private_temp, "_WINDOWS", True)
    monkeypatch.setattr(private_temp, "_windows_security_reader", lambda: (USER, read))
    monkeypatch.setattr(private_temp.tempfile, "gettempdir", lambda: str(root))
    if fault not in {"none", "leaf"}:

        def forbidden(**kwargs):
            pytest.fail("Unsafe Windows ancestry/root must be rejected before creation")

        monkeypatch.setattr(private_temp.tempfile, "TemporaryDirectory", forbidden)
    if fault == "none":
        directory = private_temp.private_temporary_directory(prefix="test-private-")
        try:
            leaf = Path(directory.name)
            root_route = list(reversed((root, *root.parents)))
            leaf_route = list(reversed((leaf, *leaf.parents)))
            expected = root_route * 2 + [root]
            expected += leaf_route * 2 + [leaf]
            assert calls == expected
        finally:
            directory.cleanup()
    else:
        with pytest.raises(OSError):
            private_temp.private_temporary_directory(prefix="test-private-")
        assert not list(root.glob("test-private-*"))
        if fault != "leaf":
            assert all(path == root or root.is_relative_to(path) for path in calls)


@pytest.mark.skipif(os.name == "nt", reason="POSIX lexical symlink routing")
@pytest.mark.parametrize("route", ["direct", "trusted-to-foreign", "foreign-target-parent"])
def test_foreign_lexical_routing_is_rejected_even_with_secure_canonical_target(
    monkeypatch, tmp_path, route
):
    root = tmp_path.resolve()
    secure = root / "secure"
    secure.mkdir(mode=0o700)
    shared = root / "sticky"
    shared.mkdir(mode=0o1777)
    shared.chmod(0o1777)
    foreign = shared / "foreign"
    foreign.symlink_to(secure, target_is_directory=True)
    selected = foreign
    if route == "trusted-to-foreign":
        selected = root / "trusted"
        selected.symlink_to(foreign, target_is_directory=True)
    elif route == "foreign-target-parent":
        foreign.unlink()
        foreign.mkdir(mode=0o700)
        nested = foreign / "nested"
        nested.symlink_to(secure, target_is_directory=True)
        selected = root / "trusted"
        selected.symlink_to(nested, target_is_directory=True)
    original = Path.lstat
    uid = os.getuid()

    def lstat(path, *args, **kwargs):
        entry = original(path, *args, **kwargs)
        if path == foreign:
            return SimpleNamespace(st_mode=entry.st_mode, st_uid=uid + 10000)
        return entry

    monkeypatch.setattr(Path, "lstat", lstat)
    assert selected.resolve(strict=True) == secure
    with pytest.raises(OSError, match="Untrusted"):
        private_temp.validate_directory(selected)


@pytest.mark.skipif(os.name == "nt", reason="POSIX lexical symlink routing")
@pytest.mark.parametrize("routing", ["alias", "lexical-dotdot", "target-dotdot"])
def test_owned_alias_cannot_hide_nonsticky_parent_or_readlink_target_route(tmp_path, routing):
    root = tmp_path.resolve()
    secure = root / "secure"
    secure.mkdir(mode=0o700)
    shared = root / "nonsticky"
    shared.mkdir()
    shared.chmod(0o777)
    unsafe_alias = shared / "alias"
    unsafe_alias.symlink_to(secure, target_is_directory=True)
    owned = root / "owned"
    if routing == "lexical-dotdot":
        selected = shared / ".." / "secure"
    else:
        target = unsafe_alias if routing == "alias" else shared / ".." / "secure"
        owned.symlink_to(target, target_is_directory=True)
        selected = owned
    with pytest.raises(OSError, match="replaced"):
        private_temp.validate_directory(selected)


@pytest.mark.skipif(os.name == "nt", reason="POSIX lexical symlink routing")
def test_trusted_root_owned_aliases_and_relative_targets_with_dotdot_work(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    private = root / "private"
    private.mkdir(mode=0o700)
    target = private / "var"
    target.mkdir(mode=0o700)
    alias = root / "var"
    alias.symlink_to("private/var", target_is_directory=True)
    nested = target / "nested"
    nested.mkdir(mode=0o700)
    child_alias = root / "relative"
    child_alias.symlink_to("var/nested/..", target_is_directory=True)
    original = Path.lstat

    def lstat(path, *args, **kwargs):
        entry = original(path, *args, **kwargs)
        if path == alias:
            return SimpleNamespace(st_mode=entry.st_mode, st_uid=0)
        return entry

    monkeypatch.setattr(Path, "lstat", lstat)
    assert private_temp.validate_directory(alias) == target
    assert private_temp.validate_directory(child_alias) == target


@pytest.mark.skipif(os.name == "nt", reason="POSIX bounded symlink routing")
@pytest.mark.parametrize("cycle", [True, False])
def test_symlink_cycles_and_excessive_chains_fail_closed(tmp_path, cycle):
    root = tmp_path.resolve()
    target = root / "target"
    target.mkdir(mode=0o700)
    if cycle:
        first, second = root / "first", root / "second"
        first.symlink_to(second, target_is_directory=True)
        second.symlink_to(first, target_is_directory=True)
    else:
        first = target
        for index in range(41):
            alias = root / f"alias-{index}"
            alias.symlink_to(first, target_is_directory=True)
            first = alias
    with pytest.raises(OSError, match="cycle|symlink limit"):
        private_temp.validate_directory(first)


@pytest.mark.parametrize("kind", ["symlink", "junction"])
def test_windows_lexical_reparse_ancestry_rejected_before_acl_following(
    monkeypatch, tmp_path, kind
):
    root = tmp_path.resolve()
    child = root / "child"
    child.mkdir()
    calls = []
    original = Path.lstat

    def lstat(path, *args, **kwargs):
        entry = original(path, *args, **kwargs)
        if path == root:
            return SimpleNamespace(
                st_mode=stat.S_IFLNK if kind == "symlink" else entry.st_mode,
                st_file_attributes=0 if kind == "symlink" else 0x400,
            )
        return entry

    def read(path):
        calls.append(path)
        assert path not in {root, child}
        return USER, [(0, 0, FULL, USER)]

    monkeypatch.setattr(private_temp, "_WINDOWS", True)
    monkeypatch.setattr(private_temp, "_windows_security_reader", lambda: (USER, read))
    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(OSError, match="reparse point"):
        private_temp.validate_directory(child)
    assert root not in calls and child not in calls


def test_windows_validator_private_requirement_is_optional(monkeypatch, tmp_path):
    root = tmp_path.resolve()

    def read(path):
        if path == root:
            return USER, [(0, 11, FULL, OTHER)]
        return USER, [(0, 0, FULL, USER)]

    monkeypatch.setattr(private_temp, "_WINDOWS", True)
    monkeypatch.setattr(private_temp, "_windows_security_reader", lambda: (USER, read))
    assert private_temp.validate_directory(root) == root
    with pytest.raises(OSError, match="not private"):
        private_temp.validate_directory(root, private_windows=True)


def test_windows_acl_failure_names_the_directory(monkeypatch, tmp_path):
    root = tmp_path.resolve()

    def read(path):
        if path == root.parent:
            return USER, [(0, 0, FULL, OTHER)]
        return USER, [(0, 0, FULL, USER)]

    monkeypatch.setattr(private_temp, "_WINDOWS", True)
    monkeypatch.setattr(private_temp, "_windows_security_reader", lambda: (USER, read))
    with pytest.raises(OSError, match="replaced by another Windows principal") as error:
        private_temp.validate_directory(root)
    assert str(error.value).endswith(f": {root.parent}")


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode-based ancestry policy")
def test_validator_messages_name_the_path_without_assuming_its_purpose(tmp_path):
    unsafe = tmp_path.resolve() / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(0o777)
    try:
        with pytest.raises(OSError) as error:
            private_temp.validate_directory(unsafe)
    finally:
        unsafe.chmod(0o700)
    assert str(error.value) == f"Directory can be replaced by another account: {unsafe}"


def test_validator_requires_existing_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        private_temp.validate_directory(tmp_path / "absent")
    file = tmp_path / "file"
    file.write_bytes(b"not a directory")
    with pytest.raises(OSError):
        private_temp.validate_directory(file)


@pytest.mark.skipif(os.name == "nt", reason="POSIX canonical directory identity")
def test_validator_returns_canonical_path_without_requiring_private_posix_mode(tmp_path):
    directory = tmp_path / "directory"
    directory.mkdir(mode=0o755)
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    assert private_temp.validate_directory(alias) == directory.resolve()
    assert private_temp.validate_directory(alias, private_windows=True) == directory.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows ACL APIs")
def test_native_windows_default_temp_root_and_new_leaf_are_private():
    directory = private_temp.private_temporary_directory(prefix="juart-private-acl-test-")
    leaf = Path(directory.name)
    try:
        assert leaf.is_dir()
        sid, read = private_temp._windows_security_reader()
        owner, aces = read(leaf)
        private_temp._check_windows_acl(owner, aces, sid, private=True)
        directory._finalizer()
        assert leaf.is_dir()
    finally:
        directory.cleanup()
    assert not leaf.exists()
