# Test plan

Shows how each requirement in [requirements.md](requirements.md) is verified.

## Strategy

### Unit tests
Read the shipped files directly: the targets in `units/`, the example configuration, `.gitignore`, the README and the tool's imports.

### Integration tests
Run the real command, `setup-bridge install` and `setup-bridge uninstall`, as a black box on a simulated computer, and check the exit status, the output, the files and the calls it makes.

- **Isolation.** Each test copies the tool folder to a temporary folder and runs it from an unrelated current directory. Its `PATH` holds only stand-ins for `systemctl`, `loginctl` and `wslpath`, a `python3`, and tripwires for programs the tool has no business running. `wslpath` answers with a stand-in for PowerShell. The environment has a temporary home and no way to a real user manager, and the harness refuses to run code that names one of these programs by an absolute path. `test_harness.py` checks all this.
- **Simulated computer.** The stand-ins (`fake_programs.py`) share one state: linked targets, linger, Task Scheduler folders and tasks, and the Windows user. A test compares the whole state before and after, so "nothing is left behind" is checked as an outcome.
- **Failures.** Any call can fail before, halfway through or after its work, or have the tool killed or interrupted during it. Every install and uninstall step is tested this way.
- **PowerShell.** The stand-in takes elevated scripts apart, recognizes what each script does, and refuses what Windows would refuse, such as creating an administrator's task without elevation. It doesn't run PowerShell, so only the manual tests prove that the scripts work. `test_scripts.py` compares every script with a reviewed copy in `tests/golden/`: after a change there, run the manual tests of 2.3, 2.5, 2.6 and 3.1 before updating the copies.
- **Task definitions.** `task_xml.py` parses the XML, event subscriptions included, and fills in Task Scheduler's defaults, so tests check meaning rather than text.

### Property-based tests
`test_properties.py` runs the same black-box command on input generated with Hypothesis, next to the hand-picked cases:

- **Refusal.** A valid text with one forbidden character, control character, separator or character XML can't hold added at any position is refused with the setting's name, and nothing changes. So is any event ID that isn't a whole number from 0 to 65535.
- **Arrival.** Valid folders, distros, Windows user names and event rules are accepted and reach the task definitions unchanged, whatever script or PowerShell and XML syntax they hold. The scripts hold exactly the expected tasks, and uninstall removes them all. Every event ID from 0 to 65535 is accepted.
- **No crash.** Whatever the configuration file holds, install succeeds, or refuses it with an error that names the file and changes nothing.

Values the requirements don't settle are in neither the valid nor the invalid input; the file's docstring lists them. A default run draws the same examples every time. `PROPERTY_SCALE=20` draws 20 times as many, new ones on every run.

### What runs in CI
All unit, integration and property-based tests, with a gate of 100% line and branch coverage on the code. The tool runs in subprocesses from temporary copies, so coverage has to measure subprocesses, select the code by a pattern such as `*/src/*`, and map the copies back to `src/`. The harness passes `COV_*` and `COVERAGE_*` variables through. `systemd-analyze verify` runs where it is installed and can write its temporary folder; otherwise those two tests are skipped.

### Manual tests
Only for what needs real Windows, Task Scheduler, WSL or a real systemd user manager. The owner runs them before a release, on a computer where losing open WSL work is fine.

- `<distro>` is the distro's name. "The log" is `journalctl --user -f` in WSL.
- Unless a row says otherwise, start from a default install.
- Turn on "Enable All Tasks History" in Task Scheduler. A task's result 0x0 only says that Windows ran its program: whether the command inside WSL worked shows in the log.
- For the tests with nobody signed in, turn off Windows' "Use my sign-in info to automatically finish setting up after an update" while they run. With it on, Windows signs the owner in by itself after a restart.
- A *distro start* is a line in `journalctl _PID=1 --grep='Startup finished'`. Other signs mislead: `journalctl --list-boots` and the kernel's "Linux version" line follow WSL's virtual machine, which can outlive the distro, and the systemd user manager can get the same process ID again.
- A *test unit* is a oneshot user service with `ExecStart=/usr/bin/logger test-unit` and `WantedBy=` the target under test, enabled with `systemctl --user enable`.

## Test cases
Tests are named `<file>::<test>` in `tests/`. A requirement with automated and manual rows has its definition checked automatically and its live effect by hand.

### 2.1 Built-in triggers and targets

| Requirement | Test | Kind |
|---|---|---|
| REQ-001 | `test_targets.py::test_one_shipped_target_per_trigger` | Unit |
| REQ-002 | `test_targets.py::test_shipped_target_holds_nothing_of_its_own` | Unit |
| REQ-002 | `test_targets.py::test_generated_target_behaves_like_a_shipped_one` | Integration |
| REQ-003 | `test_tasks.py::test_default_tasks`, `test_tasks.py::test_definitions_are_well_formed`, `test_tasks.py::test_trigger_fires_on_its_condition`, `test_tasks.py::test_lock_task_name`, `test_config.py::test_trigger_turned_off` | Integration |
| REQ-003 | Cause each condition once: restart, sign in, lock, unlock, connect and disconnect a remote session, switch accounts at the console, leave the computer idle, sleep and wake. The log shows "Reached target" for the matching target each time. | Manual |
| REQ-004 | `test_tasks.py::test_session_trigger_is_limited_to_the_user` | Integration |
| REQ-004 | Switch to another Windows account, then lock and unlock there. The log shows neither the lock nor the unlock target. | Manual |
| REQ-005 | `test_tasks.py::test_trigger_tasks_start_their_target_without_waiting` | Integration |
| REQ-005 | Attach a test unit that runs `sleep 60` to the lock target and lock. The log shows the unit started, and Task Scheduler shows "On Lock" finished within seconds, while the unit still runs. | Manual |
| REQ-006 | Attach a test unit to the lock target. Lock and unlock three times. The log shows `test-unit` three times. | Manual |
| REQ-007 | `test_targets.py::test_shipped_target_holds_nothing_of_its_own` | Unit |
| REQ-007 | `test_targets.py::test_generated_target_behaves_like_a_shipped_one` | Integration |
| REQ-007 | After the test for REQ-006, `systemctl --user is-active windows-lock.target` prints `inactive`. | Manual |
| REQ-008 | `test_tasks.py::test_trigger_fires_on_its_condition`, `test_tasks.py::test_logon_types` | Integration |
| REQ-008 | Attach a test unit to the startup target. Restart, wait five minutes at the sign-in screen, then sign in. The journal shows `test-unit` at a time before the sign-in. | Manual |
| REQ-008 | With the same test unit and Fast Startup on, choose "Shut down", turn the computer on, wait five minutes and sign in. Note whether `test-unit` ran before the sign-in, and correct the README's known limit if it did. Repeat with Fast Startup off: it ran. | Manual |
| REQ-009 | `test_tasks.py::test_logon_types` | Integration |
| REQ-010 | `test_tasks.py::test_trigger_tasks_queue_and_have_a_time_limit` | Integration |
| REQ-010 | Lock, unlock and lock again as fast as possible. The log shows the lock target reached twice and the unlock target once. | Manual |
| REQ-011 | `test_tasks.py::test_trigger_tasks_queue_and_have_a_time_limit` | Integration |
| REQ-012 | `test_tasks.py::test_idle_task_survives_the_users_return` | Integration |
| REQ-012 | Leave the computer idle until "On Idle" fires, and move the mouse at once. The log shows the idle target reached, and the task's history ends with completed, not with stopped. | Manual |

### 2.2 Event rules

| Requirement | Test | Kind |
|---|---|---|
| REQ-013 | `test_targets.py::test_one_generated_target_per_rule`, `test_tasks.py::test_rule_subscription`, `test_config.py::test_duplicate_rule_names`, `test_powershell.py::test_long_scripts` | Integration |
| REQ-014 | `test_targets.py::test_generated_target_behaves_like_a_shipped_one`, `test_targets.py::test_one_generated_target_per_rule`, `test_install.py::test_generated_target_cannot_be_written` | Integration |
| REQ-015 | `test_tasks.py::test_rule_subscription`, `test_tasks.py::test_trigger_tasks_start_their_target_without_waiting` | Integration |
| REQ-015 | Install with a rule on log `Windows PowerShell`, event ID 400, and a test unit on its target. Open Windows PowerShell. The log shows `test-unit`. | Manual |
| REQ-016 | `test_tasks.py::test_rule_subscription` | Integration |
| REQ-016 | Repeat the test for REQ-015 with `query = "*[System[EventID=400]]"` instead of the event ID. The log shows `test-unit` again. | Manual |
| REQ-017 | `test_tasks.py::test_rule_subscription` | Integration |

### 2.3 Keep-alive and update

| Requirement | Test | Kind |
|---|---|---|
| REQ-018 | `test_tasks.py::test_keepalive_with_update`, `test_tasks.py::test_keepalive_without_update`, `test_tasks.py::test_which_holds_exist` | Integration |
| REQ-018 | Install with the startup trigger and `update` off. Sign out and in, and open no terminal. After five minutes `wsl.exe --list --running` in Windows shows `<distro>`. | Manual |
| REQ-019 | `test_tasks.py::test_boot_hold`, `test_tasks.py::test_logon_types`, `test_tasks.py::test_which_holds_exist` | Integration |
| REQ-019 | With a user service that logs the time every minute, restart and leave the computer at the sign-in screen for ten minutes, well past WSL's idle timeout. Sign in. The service logged through all ten minutes, and there is one distro start since the restart. | Manual |
| REQ-019 | With the same service, restart, and at the sign-in screen put the computer to sleep for five minutes. Wake it, wait five minutes, sign in. There is one distro start since the restart, and the service logged between the wake and the sign-in. | Manual |
| REQ-020 | `test_tasks.py::test_sign_out_restart`, `test_tasks.py::test_logon_types`, `test_tasks.py::test_which_holds_exist` | Integration |
| REQ-020 | With a user service that logs the time every second, sign out, wait five minutes and sign in. The journal shows a new distro start within about 15 seconds of the sign-out, and the service logging from then until the sign-in. | Manual |
| REQ-020 | With a long-running user service that uses Windows interop, such as an SSH agent relay, sign out and in three times. After each sign-in, `ls` on the mount of a Windows drive lists its files, `cmd.exe /c ver` prints the Windows version, and the service still does its work. | Manual |
| REQ-020 | Sign out, sign in, and sign out again as soon as the desktop shows. The journal shows one new distro start per sign-out, and the distro still runs five minutes later. | Manual |
| REQ-021 | `test_tasks.py::test_sign_out_restart` | Integration |
| REQ-021 | Switch to another Windows account, sign out there and return. There is no new distro start. | Manual |
| REQ-022 | `test_tasks.py::test_keepalive_with_update`, `test_tasks.py::test_boot_hold` | Integration |
| REQ-022 | Restart, wait two minutes at the sign-in screen and sign in. The journal shows one distro start since the restart, from before the sign-in. | Manual |
| REQ-023 | `test_tasks.py::test_holds_do_not_pile_up` | Integration |
| REQ-023 | Count the holds with `pgrep -fc 'sleep infinity 0'`. In Task Scheduler, run "Start WSL2" and "Start WSL2 At Startup" while each already runs. The count is the same. | Manual |
| REQ-024 | `test_tasks.py::test_update`, `test_tasks.py::test_keepalive_with_update` | Integration |
| REQ-024 | Sign out and in, then sleep and wake. Each time, the history of "Update WSL2" shows `wsl.exe` and then `schtasks.exe` completed with result 0x0, and "Start WSL2" is running. | Manual |
| REQ-024 | Install with `update = false` and sign out and in. There is no "Update WSL2" task, and "Start WSL2" is running. | Manual |
| REQ-025 | `test_tasks.py::test_update`, `test_tasks.py::test_tasks_do_not_wait_for_the_network` | Integration |
| REQ-025 | Disconnect the computer from the network, sign out and in. The history of "Update WSL2" shows `wsl.exe` failing, and "Start WSL2" is running. | Manual |
| REQ-026 | `test_tasks.py::test_update` | Integration |

### 2.4 Configuration

| Requirement | Test | Kind |
|---|---|---|
| REQ-027 | `test_tasks.py::test_default_tasks`, `test_config.py::test_left_out_settings_keep_their_default`, `test_repository.py::test_example_installs_the_defaults` | Integration |
| REQ-028 | `test_config.py::test_left_out_settings_keep_their_default`, `test_config.py::test_other_settings_keep_their_default` | Integration |
| REQ-029 | `test_config.py::test_trigger_turned_off` | Integration |
| REQ-030 | `test_config.py::test_task_folder`, `test_config.py::test_folder_format`, `test_uninstall.py::test_root_folder_is_never_removed` | Integration |
| REQ-030 | `test_repository.py::test_example_shows_every_default` | Unit |
| REQ-031 | `test_tasks.py::test_which_holds_exist` | Integration |
| REQ-032 | `test_tasks.py::test_which_holds_exist`, `test_tasks.py::test_keepalive_without_update` | Integration |
| REQ-033 | `test_tasks.py::test_every_task_runs_on_battery_by_default`, `test_tasks.py::test_battery_setting_covers_only_its_tasks` | Integration |
| REQ-033 | `test_repository.py::test_example_shows_every_default` | Unit |
| REQ-034 | `test_config.py::test_update_needs_keepalive` | Integration |
| REQ-035 | `test_config.py::test_unknown_setting` | Integration |
| REQ-036 | `test_config.py::test_boolean_settings_take_only_booleans`, `test_config.py::test_values_that_are_no_booleans`, `test_config.py::test_text_settings_take_only_text`, `test_config.py::test_wrong_tables`, `test_config.py::test_file_that_is_not_toml`, `test_config.py::test_folder_format`, `test_config.py::test_rule_name_format`, `test_config.py::test_event_id_range`, `test_config.py::test_space_at_either_end` | Integration |
| REQ-036 | `test_properties.py::test_forbidden_character_is_refused`, `test_properties.py::test_other_event_ids_are_refused`, `test_properties.py::test_any_file_is_survived`, `test_properties.py::test_any_type_is_survived`, `test_properties.py::test_extreme_values_are_refused`, `test_properties.py::test_valid_values_arrive_unchanged` | Property |
| REQ-037 | `test_config.py::test_rule_needs_name_and_log` | Integration |
| REQ-038 | `test_config.py::test_rule_needs_one_kind_of_filter` | Integration |
| REQ-039 | `test_config.py::test_event_id_range`, `test_tasks.py::test_rule_subscription` | Integration |
| REQ-039 | `test_properties.py::test_every_event_id_is_accepted`, `test_properties.py::test_other_event_ids_are_refused`, `test_properties.py::test_extreme_values_are_refused`, `test_properties.py::test_valid_values_arrive_unchanged` | Property |
| REQ-040 | `test_config.py::test_blank_query` | Integration |
| REQ-041 | `test_config.py::test_duplicate_rule_names` | Integration |
| REQ-042 | `test_config.py::test_unknown_setting`, `test_config.py::test_boolean_settings_take_only_booleans`, `test_config.py::test_folder_format`, `test_config.py::test_rule_name_format`, `test_config.py::test_event_id_range`, `test_config.py::test_forbidden_characters`, `test_config.py::test_rule_needs_one_kind_of_filter`, `test_config.py::test_file_that_is_not_toml` | Integration |
| REQ-042 | `test_properties.py::test_forbidden_character_is_refused`, `test_properties.py::test_control_character_is_refused`, `test_properties.py::test_other_event_ids_are_refused`, `test_properties.py::test_any_file_is_survived`, `test_properties.py::test_any_type_is_survived`, `test_properties.py::test_extreme_values_are_refused` | Property |
| REQ-043 | `test_repository.py::test_example_shows_every_default` | Unit |
| REQ-043 | `test_repository.py::test_example_installs_the_defaults` | Integration |

### 2.5 Install

| Requirement | Test | Kind |
|---|---|---|
| REQ-044 | `test_install.py::test_refuses_a_second_install`, `test_install.py::test_refuses_with_an_unreadable_record`, `test_uninstall.py::test_install_works_again_afterwards` | Integration |
| REQ-045 | `test_config.py::test_file_that_is_not_toml`, `test_config.py::test_duplicate_rule_names`, `test_install.py::test_nothing_is_recorded_before_the_probe` | Integration |
| REQ-046 | `test_config.py::test_current_distro_is_checked`, `test_tasks.py::test_distro` | Integration |
| REQ-046 | In Task Scheduler, open each task. Every `wsl.exe` action names `<distro>`, except `wsl.exe --update`. | Manual |
| REQ-047 | `test_tasks.py::test_definitions_are_well_formed`, `test_install.py::test_reads_come_before_changes`, `test_install.py::test_failed_read_changes_nothing` | Integration |
| REQ-047 | Run `whoami /user` in Windows. The trigger of "Restart WSL2 After Sign-out" holds that SID, and every task runs as that account. | Manual |
| REQ-048 | `test_install.py::test_refuses_each_existing_task`, `test_install.py::test_names_the_first_existing_task`, `test_install.py::test_other_tasks_are_no_obstacle`, `test_install.py::test_tasks_are_never_replaced`, `test_install.py::test_reads_come_before_changes` | Integration |
| REQ-048 | From a second Windows account, look up one of the tasks without elevation: `$s = New-Object -ComObject Schedule.Service; $s.Connect(); $s.GetFolder('\wsl2-systemd-windows-bridge').GetTask('On Startup')`. It says that access is denied, not that the file can't be found, so an install from that account stops before it changes anything. | Manual |
| REQ-049 | `test_install.py::test_links`, `test_install.py::test_tool_folder_with_unusual_name`, `test_config.py::test_trigger_turned_off` | Integration |
| REQ-050 | `test_install.py::test_linger`, `test_install.py::test_only_keepalive`, `test_install.py::test_only_event_rules`, `test_install.py::test_failed_linger_read` | Integration |
| REQ-051 | `test_install.py::test_nothing_enabled` | Integration |
| REQ-052 | `test_tasks.py::test_default_tasks`, `test_config.py::test_task_folder`, `test_powershell.py::test_folder_reaches_every_script` | Integration |
| REQ-053 | `test_config.py::test_task_folder`, `test_uninstall.py::test_existing_task_folder_stays` | Integration |
| REQ-053 | With no task folder, run install. Task Scheduler shows the folder with every task in it. | Manual |
| REQ-054 | `test_install.py::test_order` | Integration |
| REQ-055 | `test_install.py::test_nothing_enabled`, `test_install.py::test_only_keepalive`, `test_install.py::test_only_event_rules` | Integration |
| REQ-056 | `test_install.py::test_steps_are_recorded_first`, `test_install.py::test_interrupted_install_can_be_undone`, `test_install.py::test_record_cannot_be_written` | Integration |
| REQ-057 | `test_install.py::test_failed_step_is_undone`, `test_install.py::test_task_created_after_the_probe`, `test_install.py::test_generated_target_cannot_be_written`, `test_install.py::test_failed_undo_can_be_finished_later` | Integration |
| REQ-057 | Run install and decline the UAC prompt, also the one for the undo. Install exits with 1, and no target is linked. A later uninstall with the prompt accepted exits with 0 and leaves no record. | Manual |
| REQ-058 | `test_install.py::test_failed_step_is_undone`, `test_install.py::test_failed_read_changes_nothing`, `test_install.py::test_missing_powershell`, `test_install.py::test_refuses_each_existing_task` | Integration |

### 2.6 Uninstall

| Requirement | Test | Kind |
|---|---|---|
| REQ-059 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_order`, `test_uninstall.py::test_ignores_the_configuration`, `test_uninstall.py::test_works_outside_the_installing_distro_environment`, `test_uninstall.py::test_only_its_own_targets` | Integration |
| REQ-060 | `test_uninstall.py::test_holds_are_ended`, `test_uninstall.py::test_no_hold_to_end`, `test_uninstall.py::test_holds_that_cannot_be_ended`, `test_uninstall.py::test_holds_outlast_a_declined_removal` | Integration |
| REQ-060 | Restart, sign in and note `pgrep -fa 'sleep infinity 0'`. Run uninstall from a terminal: the same command then shows nothing. Sign out and in: `ls` on the mount of a Windows drive lists its files. | Manual |
| REQ-061 | `test_uninstall.py::test_reverses_everything`, `test_install.py::test_install_killed_between_two_tasks` | Integration |
| REQ-061 | Run uninstall after a default install. Task Scheduler shows neither the tasks nor the folder. | Manual |
| REQ-062 | `test_install.py::test_hidden_task_survives_the_undo`, `test_uninstall.py::test_task_of_another_install_stays` | Integration |
| REQ-062 | After install, delete "On Lock" in Task Scheduler and create a task of your own with that name in the same folder. Run uninstall: it warns about that task, exits with 0, and only that task and the folder are left. | Manual |
| REQ-063 | `test_uninstall.py::test_existing_task_folder_stays`, `test_uninstall.py::test_created_folder_in_use_stays`, `test_uninstall.py::test_root_folder_is_never_removed` | Integration |
| REQ-063 | After install, add a task of your own to the task folder and run uninstall. Only your task and the folder are left, and the exit status is 0. Repeat with an empty folder inside the task folder instead. | Manual |
| REQ-064 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_linger_that_was_on_stays` | Integration |
| REQ-065 | `test_uninstall.py::test_command_for_linger` | Integration |
| REQ-066 | `test_uninstall.py::test_order`, `test_uninstall.py::test_failed_stop` | Integration |
| REQ-067 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_order`, `test_uninstall.py::test_work_already_gone_counts_as_undone`, `test_uninstall.py::test_only_its_own_targets` | Integration |
| REQ-067 | Run uninstall. `systemctl --user list-unit-files 'windows-*'` lists nothing. | Manual |
| REQ-068 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_generated_target_cannot_be_deleted` | Integration |
| REQ-069 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_generated_folder_in_use_stays` | Integration |
| REQ-070 | `test_uninstall.py::test_failed_step_is_kept_and_the_rest_undone`, `test_uninstall.py::test_every_step_fails`, `test_uninstall.py::test_failed_stop`, `test_uninstall.py::test_missing_powershell` | Integration |
| REQ-071 | `test_uninstall.py::test_failed_step_is_kept_and_the_rest_undone`, `test_uninstall.py::test_every_step_fails`, `test_powershell.py::test_elevated_error_is_reported` | Integration |
| REQ-072 | `test_uninstall.py::test_work_already_gone_counts_as_undone`, `test_uninstall.py::test_created_folder_in_use_stays`, `test_uninstall.py::test_install_works_again_afterwards` | Integration |
| REQ-072 | Delete "On Lock" in Task Scheduler and run uninstall: it exits with 0 and leaves no record. Repeat after deleting every task and the folder. | Manual |
| REQ-073 | `test_uninstall.py::test_failed_step_is_kept_and_the_rest_undone`, `test_uninstall.py::test_every_step_fails`, `test_install.py::test_failed_undo_can_be_finished_later` | Integration |
| REQ-074 | `test_uninstall.py::test_without_a_record` | Integration |
| REQ-075 | `test_uninstall.py::test_unreadable_record` | Integration |

### 3.1 Security

| Requirement | Test | Kind |
|---|---|---|
| REQ-076 | `test_config.py::test_forbidden_characters`, `test_config.py::test_rule_name_format`, `test_config.py::test_current_distro_is_checked` | Integration |
| REQ-076 | `test_properties.py::test_forbidden_character_is_refused`, `test_properties.py::test_valid_values_arrive_unchanged` | Property |
| REQ-077 | `test_config.py::test_control_characters`, `test_config.py::test_line_break_at_the_end` | Integration |
| REQ-077 | `test_properties.py::test_control_character_is_refused` | Property |
| REQ-078 | `test_tasks.py::test_rule_subscription`, `test_tasks.py::test_user_name_is_escaped` | Integration |
| REQ-078 | `test_properties.py::test_valid_values_arrive_unchanged` | Property |
| REQ-079 | `test_powershell.py::test_elevation` | Integration |
| REQ-080 | `test_powershell.py::test_elevation`, `test_powershell.py::test_failed_install_asks_at_most_once_each` | Integration |
| REQ-080 | Run install, then uninstall. Each shows exactly one UAC prompt and exits with 0. | Manual |
| REQ-081 | `test_tasks.py::test_run_levels` | Integration |
| REQ-082 | `test_tasks.py::test_run_levels` | Integration |
| REQ-083 | `test_tasks.py::test_no_credentials`, `test_tasks.py::test_logon_types` | Integration |
| REQ-084 | `test_powershell.py::test_elevated_run_cleans_up` | Integration |
| REQ-084 | After an install, after an uninstall and after an install whose UAC prompt was declined, `%TEMP%` holds no file named `wsl2-systemd-windows-bridge-install.*`. | Manual |
| REQ-085 | `test_repository.py::test_nothing_personal` | Unit |
| REQ-085 | `test_tasks.py::test_tasks_name_windows_programs_bare` | Integration |

### 3.2 Privacy

| Requirement | Test | Kind |
|---|---|---|
| REQ-086 | `test_repository.py::test_no_network_modules` | Unit |
| REQ-086 | `test_tasks.py::test_tasks_name_windows_programs_bare`, `test_tasks.py::test_tasks_do_not_wait_for_the_network` | Integration |
| REQ-087 | `test_install.py::test_user_stays_out_of_local_files` | Integration |
| REQ-088 | `test_repository.py::test_local_files_are_ignored` | Unit |

### 3.3 Logging

| Requirement | Test | Kind |
|---|---|---|
| REQ-089 | `test_command_line.py::test_log_of_successful_commands`, `test_command_line.py::test_log_goes_to_standard_error` | Integration |
| REQ-090 | `test_command_line.py::test_log_of_failed_command`, `test_install.py::test_failed_step_is_undone`, `test_uninstall.py::test_failed_step_is_kept_and_the_rest_undone`, `test_powershell.py::test_elevated_error_is_reported` | Integration |
| REQ-091 | `test_command_line.py::test_powershell_runs_are_described` | Integration |
| REQ-092 | Lock and unlock twice. `journalctl --user` shows "Reached target" and then "Stopped target" for the lock target twice, and the same for the unlock target. | Manual |

### 3.4 Reliability

| Requirement | Test | Kind |
|---|---|---|
| REQ-093 | `test_powershell.py::test_scripts_stop_at_the_first_error` | Integration |
| REQ-094 | `test_powershell.py::test_scripts_stop_at_the_first_error`, `test_powershell.py::test_exit_status_decides` | Integration |
| REQ-095 | `test_powershell.py::test_elevated_error_is_reported` | Integration |
| REQ-095 | Run install and decline the UAC prompt. The log says that the operation was canceled by the user. | Manual |
| REQ-096 | `test_powershell.py::test_long_scripts` | Integration |
| REQ-096 | Install with 100 event rules, then uninstall. Both exit with 0, and in between Task Scheduler shows 100 rule tasks. | Manual |
| REQ-097 | `test_powershell.py::test_non_ascii_text`, `test_powershell.py::test_elevated_error_is_reported`, `test_tasks.py::test_rule_subscription`, `test_tasks.py::test_user_name_is_escaped`, `test_config.py::test_task_folder`, `test_install.py::test_tool_folder_with_unusual_name` | Integration |
| REQ-097 | `test_properties.py::test_valid_values_arrive_unchanged` | Property |
| REQ-097 | Install with `folder = '\Größe 日本\'`. Task Scheduler shows the folder under that name, and uninstall removes it. | Manual |
| REQ-098 | `test_install.py::test_interrupted_install_can_be_undone`, `test_install.py::test_install_killed_between_two_tasks` | Integration |

### 3.6 Compatibility

| Requirement | Test | Kind |
|---|---|---|
| REQ-099 | Run install and uninstall on WSL2 with `systemd=true` in `/etc/wsl.conf` and Windows interop on. Both exit with 0. | Manual |
| REQ-099 | `test_install.py::test_missing_powershell` (interop off) | Integration |
| REQ-100 | `test_repository.py::test_standard_library_only` | Unit |
| REQ-101 | `test_powershell.py::test_powershell_is_found_through_wslpath` | Integration |
| REQ-102 | `test_targets.py::test_shipped_targets_pass_verification` | Unit |
| REQ-102 | `test_targets.py::test_generated_targets_pass_verification` | Integration |

### 3.7 Operations

| Requirement | Test | Kind |
|---|---|---|
| REQ-103 | `test_command_line.py::test_no_action`, `test_command_line.py::test_no_other_action` | Integration |
| REQ-104 | `test_command_line.py::test_no_action` | Integration |
| REQ-105 | `test_command_line.py::test_no_action` | Integration |
| REQ-106 | `test_install.py::test_success`, `test_install.py::test_nothing_enabled` | Integration |
| REQ-107 | `test_uninstall.py::test_reverses_everything`, `test_uninstall.py::test_work_already_gone_counts_as_undone`, `test_uninstall.py::test_created_folder_in_use_stays` | Integration |
| REQ-108 | `test_uninstall.py::test_failed_step_is_kept_and_the_rest_undone`, `test_uninstall.py::test_every_step_fails`, `test_uninstall.py::test_missing_powershell` | Integration |
| REQ-109 | `test_repository.py::test_readme_says_the_tool_folder_must_stay` | Unit |
