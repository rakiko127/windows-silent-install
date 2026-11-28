import platform
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services.computer_management import (
    NETSETUP_ACCT_CREATE,
    NETSETUP_DOMAIN_NAME,
    NETSETUP_JOIN_DOMAIN,
    NETSETUP_WORKGROUP_NAME,
    ComputerJoinStatus,
    ComputerManagementError,
    _join_domain,
    _rename_domain_member,
    join_ad_domain,
    rename_computer,
)


class ComputerManagementTests(unittest.TestCase):
    def test_rejects_invalid_computer_names_before_windows_changes(self) -> None:
        with (
            patch("services.computer_management._require_administrator") as require_admin,
            patch("services.computer_management._set_local_computer_name") as rename,
        ):
            with self.assertRaisesRegex(ComputerManagementError, "1-15"):
                rename_computer("invalid computer name")

        require_admin.assert_not_called()
        rename.assert_not_called()

    def test_renames_a_workgroup_computer_without_domain_credentials(self) -> None:
        status = ComputerJoinStatus("WORKGROUP", NETSETUP_WORKGROUP_NAME)

        with (
            patch("services.computer_management._require_administrator"),
            patch(
                "services.computer_management.get_computer_join_status",
                return_value=status,
            ),
            patch(
                "services.computer_management._has_pending_computer_name_change",
                return_value=False,
            ),
            patch(
                "services.computer_management._set_local_computer_name"
            ) as set_local_name,
        ):
            changed = rename_computer("New-Computer")

        self.assertTrue(changed)
        set_local_name.assert_called_once_with("New-Computer")

    def test_renames_domain_member_through_ad_aware_api(self) -> None:
        status = ComputerJoinStatus("corp.example", NETSETUP_DOMAIN_NAME)

        with (
            patch("services.computer_management._require_administrator"),
            patch(
                "services.computer_management.get_computer_join_status",
                return_value=status,
            ),
            patch(
                "services.computer_management._has_pending_computer_name_change",
                return_value=False,
            ),
            patch(
                "services.computer_management._rename_domain_member"
            ) as rename_domain_member,
        ):
            changed = rename_computer(
                "New-Computer",
                r"CORP\operator",
                "temporary-secret",
            )

        self.assertTrue(changed)
        rename_domain_member.assert_called_once_with(
            "New-Computer",
            r"CORP\operator",
            "temporary-secret",
        )

    def test_join_uses_domain_credentials_and_standard_join_flags(self) -> None:
        join_domain = Mock(return_value=0)
        netapi32 = SimpleNamespace(NetJoinDomain=join_domain)

        with patch(
            "services.computer_management._load_netapi32",
            return_value=netapi32,
        ):
            _join_domain("corp.example", r"CORP\operator", "temporary-secret")

        join_domain.assert_called_once_with(
            None,
            "corp.example",
            None,
            r"CORP\operator",
            "temporary-secret",
            NETSETUP_JOIN_DOMAIN | NETSETUP_ACCT_CREATE,
        )

    def test_domain_rename_updates_the_joined_machine_account(self) -> None:
        rename_machine = Mock(return_value=0)
        netapi32 = SimpleNamespace(NetRenameMachineInDomain=rename_machine)

        with patch(
            "services.computer_management._load_netapi32",
            return_value=netapi32,
        ):
            _rename_domain_member(
                "New-Computer",
                r"CORP\operator",
                "temporary-secret",
            )

        rename_machine.assert_called_once_with(
            None,
            "New-Computer",
            r"CORP\operator",
            "temporary-secret",
            0,
        )

    def test_join_rejects_computers_already_joined_to_a_domain(self) -> None:
        status = ComputerJoinStatus("corp.example", NETSETUP_DOMAIN_NAME)
        with (
            patch("services.computer_management._require_administrator"),
            patch(
                "services.computer_management.get_computer_join_status",
                return_value=status,
            ),
            patch(
                "services.computer_management._join_domain"
            ) as join_domain,
        ):
            with self.assertRaisesRegex(ComputerManagementError, "already joined"):
                join_ad_domain("other.example")

        join_domain.assert_not_called()

    def test_join_requires_pending_computer_name_change_to_be_restarted(self) -> None:
        status = ComputerJoinStatus("WORKGROUP", NETSETUP_WORKGROUP_NAME)
        with (
            patch("services.computer_management._require_administrator"),
            patch(
                "services.computer_management.get_computer_join_status",
                return_value=status,
            ),
            patch(
                "services.computer_management._has_pending_computer_name_change",
                return_value=True,
            ),
            patch(
                "services.computer_management._join_domain"
            ) as join_domain,
        ):
            with self.assertRaisesRegex(ComputerManagementError, "Restart Windows"):
                join_ad_domain("corp.example")

        join_domain.assert_not_called()

    def test_rejects_partial_credentials_without_calling_windows_api(self) -> None:
        with (
            patch("services.computer_management._require_administrator") as require_admin,
            patch(
                "services.computer_management.get_computer_join_status"
            ) as get_status,
        ):
            with self.assertRaisesRegex(ComputerManagementError, "both a domain account"):
                join_ad_domain("corp.example", username=r"CORP\operator")

        require_admin.assert_not_called()
        get_status.assert_not_called()

    def test_rejects_invalid_domain_names_before_windows_changes(self) -> None:
        with patch(
            "services.computer_management._require_administrator"
        ) as require_admin:
            with self.assertRaisesRegex(ComputerManagementError, "valid AD domain"):
                join_ad_domain("corp..example")

        require_admin.assert_not_called()

    def test_current_computer_name_is_a_no_op(self) -> None:
        current_name = platform.node().split(".", 1)[0]
        with (
            patch("services.computer_management._require_administrator"),
            patch(
                "services.computer_management.get_computer_join_status"
            ) as get_status,
        ):
            changed = rename_computer(current_name.lower())

        self.assertFalse(changed)
        get_status.assert_not_called()

    def test_domain_api_errors_do_not_include_the_password(self) -> None:
        secret = "never-include-this-secret"
        join_domain = Mock(return_value=5)
        netapi32 = SimpleNamespace(NetJoinDomain=join_domain)

        with (
            patch(
                "services.computer_management._load_netapi32",
                return_value=netapi32,
            ),
            patch(
                "services.computer_management._format_windows_error",
                return_value="Access is denied.",
            ),
        ):
            with self.assertRaises(ComputerManagementError) as raised:
                _join_domain("corp.example", r"CORP\operator", secret)

        self.assertNotIn(secret, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
