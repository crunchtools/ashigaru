# Spec 002: Desk Invariants

- **Status**: Implemented
- **Author**: Scott McCarty
- **Date**: 2026-12-25
- **Supersedes**: 001-run-dashboard

The Desk's core rules. Each names the test that enforces it; a change that breaks one fails CI. Change a rule here first, then its test, then the code.

1. Every piece of work has an aN id, minted only at intake or triage, never by a seat; a trusted author's (aN) in a title is honoured, a stranger's ignored — `tests/test_desk_api.py::test_subject_key_and_id_are_unique`, `tests/test_desk_auth.py::test_only_admins_create_items_and_ci_only_reads`, `tests/test_desk_auth.py::test_filing_a_child_is_retired_and_a_seat_files_nothing`, `tests/test_desk_mcp.py::test_desk_create_records_a_finding_in_triage_and_is_admin_only`, `tests/test_desk_webhooks.py::test_an_edit_that_adds_an_id_folds_the_untouched_intake_item`, `tests/test_desk_webhooks.py::test_a_strangers_edit_that_adds_an_id_folds_nothing`, `tests/test_desk_webhooks.py::test_a_strangers_pr_with_a_trailer_is_not_linked`.
2. Every open item is in exactly one board station (Intake, Triage, Waiting for a free seat, Working, Finished), the one its state names, whatever its kind, mode, lane or seat, Scott's own sessions included; NEEDS rows are extra, never a substitute; Shipped holds the stories done in the last 24 hours, and only it does — `tests/test_desk_invariants.py::test_every_open_item_is_in_exactly_one_station_and_the_check_round`, `tests/test_desk_ui.py::test_scotts_sessions_are_working_cards_and_no_strip`, `tests/test_desk_invariants.py::test_a_story_done_in_the_last_day_is_only_in_shipped`.
3. A split parent shows through its children; an item nobody split, outcome or story, shows itself — `tests/test_desk_invariants.py::test_a_split_parent_shows_through_its_children_and_an_unsplit_one_itself`.
4. The check table (`work`) lists the same set of items as the open stations — `tests/test_desk_invariants.py::test_every_open_item_is_in_exactly_one_station_and_the_check_round`, `tests/test_desk_invariants.py::test_a_split_parent_shows_through_its_children_and_an_unsplit_one_itself`.
5. States run triage → queued → assigned → working → review → done, or end blocked, wontdo or abandoned; triage leaves only for the queue, sized, or closed — `tests/test_desk_links.py::test_an_item_in_triage_never_goes_straight_to_a_seat`, `tests/test_desk_links.py::test_an_item_leaves_triage_for_the_queue_only_with_a_size`, `tests/test_desk_auth.py::test_report_contract_maps_onto_the_item`.
6. Shipped is sealed: an item shipped in a merged release refuses every change, even an admin's; follow-up work is a new item — `tests/test_desk_tree.py::test_an_item_shipped_in_a_merged_release_is_sealed_for_everyone`, `tests/test_desk_auth.py::test_a_seat_cannot_reopen_or_file_under_a_closed_item`.
7. One release in flight per repo — `tests/test_desk_tree.py::test_one_release_in_flight_per_repo`, `tests/test_desk_concurrency.py::test_one_release_in_flight_per_repo`.
8. Every work card carries the same fields — `tests/test_desk_invariants.py::test_every_open_item_is_in_exactly_one_station_and_the_check_round`, at one fixed rendered size with the title clamped to two lines and no buttons or source on the card — `tests/test_desk_ui.py::test_every_card_on_the_board_carries_the_same_fields_at_one_fixed_size`.
