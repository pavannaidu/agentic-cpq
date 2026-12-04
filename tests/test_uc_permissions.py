from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "bootstrap"))
permissions = importlib.import_module("uc_permissions")


def check(get_effective, **changes):
    arguments = dict(securable_type="table", full_name="catalog.schema.synthetic_accounts",
                     principal="app-principal", privilege="SELECT")
    arguments.update(changes)
    return permissions.has_effective_privilege(NS(grants=NS(get_effective=get_effective)), **arguments)


def test_principal_filtered_api_group_inheritance_is_authoritative():
    get = Mock(return_value=NS(privilege_assignments=[NS(principal="account users", privileges=[
        NS(privilege=NS(value="SELECT"), inherited_from_name="catalog", inherited_from_type="CATALOG"),
    ])]))
    assert check(get)
    get.assert_called_once_with(securable_type="table", full_name="catalog.schema.synthetic_accounts",
                                principal="app-principal", max_results=0)


def test_empty_pages_do_not_end_effective_permission_pagination():
    get = Mock(side_effect=[
        {"privilege_assignments": [], "next_page_token": "next-page"},
        {"privilege_assignments": [{"principal": "account users", "privileges": [{"privilege": "SELECT"}]}]},
    ])
    assert check(get)
    assert get.call_args.kwargs["page_token"] == "next-page"
    assert get.call_args.kwargs["principal"] == "app-principal"


def test_missing_privilege_is_not_assumed_from_another_privilege():
    get = Mock(return_value=NS(privilege_assignments=[NS(privileges=[NS(privilege="USE_SCHEMA")])]))
    assert check(get) is False


def test_all_privileges_covers_read_access_but_does_not_invent_manage():
    get = Mock(return_value=NS(privilege_assignments=[NS(privileges=[NS(privilege="ALL_PRIVILEGES")])]))
    assert check(get)
    assert check(get, privilege="MANAGE") is False


@pytest.mark.parametrize("principal", ["", "  ", None])
def test_unfiltered_permission_queries_are_never_allowed(principal):
    get = Mock()
    with pytest.raises(ValueError, match="non-empty principal"):
        check(get, principal=principal)
    get.assert_not_called()


def test_permission_read_failure_never_becomes_proven_access():
    get = Mock(side_effect=PermissionError("permission inspection denied"))
    with pytest.raises(RuntimeError, match="Cannot inspect effective SELECT") as raised:
        check(get)
    assert isinstance(raised.value.__cause__, PermissionError)


@pytest.mark.parametrize("response", [None, object(), {"privilege_assignments": "not-a-list"}])
def test_uninspectable_responses_fail_instead_of_assuming_missing_or_existing_access(response):
    with pytest.raises(RuntimeError, match="Invalid effective-permissions response"):
        check(Mock(return_value=response))


def test_repeated_pagination_token_fails_instead_of_looping():
    get = Mock(return_value=NS(privilege_assignments=[], next_page_token="same-page"))
    with pytest.raises(RuntimeError, match="pagination did not advance"):
        check(get)
    assert get.call_count == 2
