"""Golden v0.20 tool sets per profile (not a test module).

These are the name sets core/tool_policy.py held before the policy became
effect-based (plus the full-only set, previously implied). The registry and
the effect-based policy must reproduce them exactly.
"""

READ_TOOLS = frozenset({
    "get_capabilities", "get_language_reference", "get_project_setting",
    "get_project_structure", "get_status", "inspect_parameter_csv",
    "inspect_remoteconnect_bulk_edit_workbook",
    "inspect_remoteconnect_configuration_relationships", "inspect_remoteconnect_project",
    "inventory_remoteconnect_configuration", "list_data_types", "list_variables",
    "read_remoteconnect_feedback", "read_remoteconnect_import_report", "read_section",
    "read_st_source", "validate_xml",
    # Phase 7 addition (deliberate): offline comparison of two configuration workbooks.
    "diff_remoteconnect_configuration_workbooks",
})
SESSION_TOOLS = frozenset({
    "close_project", "open_project", "open_remoteconnect_logic",
})
OFFLINE_TOOLS = READ_TOOLS | SESSION_TOOLS | frozenset({
    "analyze_project", "apply_remoteconnect_configuration_copy", "audit_remoteconnect_project",
    "build_project", "build_remoteconnect_logic_copy", "create_parameter_csv_copy",
    "create_remoteconnect_bulk_edit_copy", "create_remoteconnect_configuration_project",
    "create_remoteconnect_objects_copy", "create_remoteconnect_parent_entities_copy",
    "create_remoteconnect_project", "create_section", "create_variable", "delete_section",
    "delete_variable", "export_project", "export_remoteconnect_configuration", "export_xml",
    "import_xml", "save_project", "update_variable", "write_st_logic",
    # Phase 7 addition (deliberate): copies or extracts a bundle into a write root.
    "stage_remoteconnect_project",
})
FULL_ONLY_TOOLS = frozenset({
    "add_drop", "add_dtm", "add_io_module", "add_network", "add_rack", "change_cpu",
    "configure_cpu_ethernet", "create_animation_table", "create_task", "delete_animation_table",
    "delete_dtm", "get_dtm_control_parameters", "get_dtm_dataset", "get_hardware",
    "get_master_dtm_dataset", "list_animation_tables", "list_dtms", "list_networks",
    "new_project", "place_fb_in_ladder", "remove_io_module",
    "replace_io_module", "replace_rack", "set_dtm_address", "set_dtm_control_parameters",
    "set_dtm_dataset", "set_master_dtm_dataset", "set_network_ip", "set_project_settings",
    "use_fb_in_ladder",
})
# Phase 6 removal (deliberate): show_ui and open_animation_table drove the vendor
# desktop window; the server is headless.
# Phase 3 additions (deliberate): RemoteConnect online plans. They only plan,
# so they are READ operations raised to the full profile.
PHASE3_PLAN_TOOLS = frozenset({
    "plan_remoteconnect_comm_set", "plan_remoteconnect_download", "plan_remoteconnect_write_configuration",
})
# Phase 4 additions (deliberate): plans for the Control Expert simulator, PLC and
# Modbus operations. They return tickets, so they are READ raised to full.
PHASE4_PLAN_TOOLS = frozenset({
    "plan_plc_command", "plan_plc_transfer", "plan_start_simulator", "plan_stop_simulator", "plan_write_tags",
})
ONLINE_TOOLS = frozenset({
    "modbus_connect", "modbus_disconnect", "modbus_status", "plc_command", "plc_connect",
    "plc_disconnect", "plc_setup_connection", "plc_state", "plc_transfer", "read_tags",
    "start_simulator", "stop_simulator", "write_tags",
    # Phase 3 addition (deliberate): returns a plan; execution awaits commit_ticket.
    "probe_remoteconnect_controller",
    # Phase 4 addition (deliberate): commits a ticket after the user confirms it.
    "commit_ticket",
})
# Phase 7 additions (deliberate): read-only device contact is ticketed too, so
# reading identity or configuration back from an RTU is planned, then committed.
PHASE7_PLAN_TOOLS = frozenset({
    "plan_remoteconnect_read_configuration", "plan_remoteconnect_read_identity",
})
PLAN_TOOLS = PHASE3_PLAN_TOOLS | PHASE4_PLAN_TOOLS | PHASE7_PLAN_TOOLS

PROFILE_TOOLS = {
    ("inspect", False): READ_TOOLS | SESSION_TOOLS,
    ("offline", False): OFFLINE_TOOLS,
    ("full", False): OFFLINE_TOOLS | FULL_ONLY_TOOLS | PLAN_TOOLS,
    ("full", True): OFFLINE_TOOLS | FULL_ONLY_TOOLS | PLAN_TOOLS | ONLINE_TOOLS,
}
