"""Write a synthetic RemoteConnect Object Bulk Edit workbook for tests.

The workbook follows the 25-sheet layout that RemoteConnect exports
(``(0) Export Settings`` to ``(28) Legacy DLOG``): key/value sheets carry
``Id, Label, Value`` rows; table sheets carry a label row, a machine field
row and then data rows. Every value is invented. Addresses use the RFC 5737
documentation ranges.

Usage: ``python tools/make_bulk_edit_workbook.py OUTPUT.xls``. Tests import
``write_workbook`` and generate a fresh copy in a temporary directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

EXPORT_SETTINGS = (
    ("ImportMethod", "Import Method", "Replace all configuration <0>"),
    ("ExportFileVersion", "Export File Version", "v3.0"),
    ("ExportLanguage", "Export Language", "en-US (English (United States))"),
    ("DtmVersion", "DTM Version", "v4.6.0"),
)

PROJECT_SETTINGS = (
    ("RtuProjectSettingsDeviceType", "Device Type", "SCADAPack 574 <42>"),
    ("RtuProjectSettingsDnpMasterSelected", "DNP3 Data Concentrator Client", "Enabled <1>"),
    ("RtuProjectSettingsDnpSlaveSelected", "DNP3 Outstation", "Enabled <1>"),
    ("RtuProjectSettingsDnpSlaveNumberOfMasters", "Number of DNP3 Controlling Stations", "1 Station"),
    ("RtuProjectSettingsModbusRtuMasterSelected", "Modbus RTU Client", "Disabled <0>"),
    ("RtuProjectSettingsModbusRtuSlaveSelected", "Modbus RTU Server", "Enabled <1>"),
    ("RtuProjectSettingsModbusTcpClientSelected", "Modbus IP Clients", "Enabled <1>"),
    ("RtuProjectSettingsModbusTcpServerSelected", "Modbus IP Servers", "Enabled <1>"),
    ("RtuProjectSettingsDataLoggingSelected", "Enable Data Logging", "Enabled <1>"),
    ("RtuProjectSettingsLegacyDlogSelected", "Enable Legacy DLOG", "Disabled <0>"),
)

PARAMETERS = (
    ("RtuSettingsBasicGeneralRtuDnpAddress", "SCADAPack DNP3 Address", 10),
    ("RtuSettingsAdvancedIdStringsLocationName", "Location Name", "Example site"),
    ("RtuSettingsAdvancedIdStringsDeviceName", "Device Name", "Example RTU"),
    ("RtuSettingsAdvancedRtuControlsLowVoltageAlarm", "Low Voltage Alert Level", 11.5),
)

TABLES = (
    ('(2) Objects', (
        ('EnableImport', 'Enable Import'),
        ('ObjSequenceId', 'Object Sequence Id'),
        ('ObjectLockedState', 'Object Locked'),
        ('ObjName', 'Name - Do not modify an existing Name'),
        ('DataType', 'Data Type'),
        ('LogicVariableType', 'Logic Variable Type'),
        ('LogicTask', 'Logic Task'),
        ('Comment', 'Comment'),
        ('ObjGroup', 'Object Grouping'),
        ('Dnp3PointNumber', 'DNP3 Point Number'),
        ('Dnp3StaticObjType', 'DNP3 Static Group and Variation'),
        ('Master1PointDataClass', 'DNP3 Controlling Station 1 Point Data Class'),
        ('Master2PointDataClass', 'DNP3 Controlling Station 2 Point Data Class'),
        ('Master3PointDataClass', 'DNP3 Controlling Station 3 Point Data Class'),
        ('ModbusRegister', 'Modbus Register'),
        ('ModbusDataType', 'Modbus Data Type'),
        ('IecIoa', ''),
        ('IecAsdu', ''),
        ('IecEnableCyclicScan', ''),
        ('Iec104MonitorIoa', 'IEC 60870-5-104 IOA (Monitor)'),
        ('Iec104MonitorAsdu', 'IEC 60870-5-104 ASDU (Monitor)'),
        ('Iec104MonitoEnableCycleTime', 'IEC 60870-5-104 Enable Cyclic Scan'),
        ('Iec104ControlIoa', 'IEC 60870-5-104 IOA (Control)'),
        ('Iec104ControlAsdu', 'IEC 60870-5-104 ASDU (Control)'),
        ('ExclusiveLogicControl', 'Exclusive (Write-only) Logic Control'),
        ('AnalogRawMinimum', 'Analog Raw Minimum'),
        ('AnalogRawMaximum', 'Analog Raw Maximum'),
        ('AnalogEngineeringMinimum', 'Analog Engineering Minimum'),
        ('AnalogEngineeringMaximum', 'Analog Engineering Maximum'),
        ('AnalogEventDeviationType', 'Analog Event Deviation Type'),
        ('AnalogEventDeviation', 'Analog Event Deviation'),
        ('AnalogUnsolicited', 'Analog Value Deviation Unsolicited'),
        ('AnalogAlarmSetTimeDeadband', 'Analog Alert Set Time Deadband'),
        ('AnalogAlarmClearTimeDeadband', 'Analog Alert Clear Time Deadband'),
        ('AnalogAlarmClearValueDeadband', 'Analog Alert Clear Value Deadband'),
        ('AnalogAlarmInhibit', 'Analog Event/Alert Inhibit'),
        ('AnalogOverRangeLimit', 'Analog Over Range Limit'),
        ('AnalogUnderRangeLimit', 'Analog Under Range Limit'),
        ('AnalogZeroThresholdLimit', 'Analog Zero Threshold Limit'),
        ('AnalogRangeLimitsUnsolicited', 'Analog Range Limits Unsolicited'),
        ('AnalogPeriod', 'Analog Period'),
        ('AnalogRateOfRise', 'Analog Rate of Rise'),
        ('AnalogRateOfFall', 'Analog Rate of Fall'),
        ('AnalogNoChangeTime', 'Analog No Change Time'),
        ('AnalogNoChange', 'Analog No Change'),
        ('AnalogLimit4HEnabled', 'Analog Limit 4H'),
        ('AnalogLimit4HUnsolicited', 'Analog Limit 4H Unsolicited'),
        ('AnalogLimit4HValue', 'Analog Limit 4H Value'),
        ('AnalogLimit3HEnabled', 'Analog Limit 3H'),
        ('AnalogLimit3HUnsolicited', 'Analog Limit 3H Unsolicited'),
        ('AnalogLimit3HValue', 'Analog Limit 3H Value'),
        ('AnalogLimit2HEnabled', 'Analog Limit 2H'),
        ('AnalogLimit2HUnsolicited', 'Analog Limit 2H Unsolicited'),
        ('AnalogLimit2HValue', 'Analog Limit 2H Value'),
        ('AnalogLimit1HEnabled', 'Analog Limit 1H'),
        ('AnalogLimit1HUnsolicited', 'Analog Limit 1H Unsolicited'),
        ('AnalogLimit1HValue', 'Analog Limit 1H Value'),
        ('AnalogLimit1LEnabled', 'Analog Limit 1L'),
        ('AnalogLimit1LUnsolicited', 'Analog Limit 1L Unsolicited'),
        ('AnalogLimit1LValue', 'Analog Limit 1L Value'),
        ('AnalogLimit2LEnabled', 'Analog Limit 2L'),
        ('AnalogLimit2LUnsolicited', 'Analog Limit 2L Unsolicited'),
        ('AnalogLimit2LValue', 'Analog Limit 2L Value'),
        ('AnalogLimit3LEnabled', 'Analog Limit 3L'),
        ('AnalogLimit3LUnsolicited', 'Analog Limit 3L Unsolicited'),
        ('AnalogLimit3LValue', 'Analog Limit 3L Value'),
        ('AnalogLimit4LEnabled', 'Analog Limit 4L'),
        ('AnalogLimit4LUnsolicited', 'Analog Limit 4L Unsolicited'),
        ('AnalogLimit4LValue', 'Analog Limit 4L Value'),
        ('DigitalOutputPulseTime', 'Digital Output Pulse Time'),
        ('DigitalDebounceTime', 'Digital Debounce Time'),
        ('DigitalInvertState', 'Digital Invert State'),
        ('DigitalAlarmSetTimeDeadband', 'Digital Alert Set Time Deadband'),
        ('DigitalAlarmClearTimeDeadband', 'Digital Alert Clear Time Deadband'),
        ('DigitalUnsolicited', 'Digital Event Unsolicited'),
        ('DigitalAlarmInhibit', 'Digital Event/Alert Inhibit'),
        ('DigitalAlarmActiveInhibit', 'Digital Alert Active State'),
        ('CounterChangeDeviation', 'Counter Change Deviation'),
        ('CounterHighLimit', 'Counter High Limit'),
        ('CounterUnsolicited', 'Counter Event Unsolicited'),
        ('CounterAlarmInhibit', 'Counter Event/Alert Inhibit'),
        ('CounterPeriodicEventRate', 'Counter Periodic Event Rate'),
        ('CounterPeriodicEventOffset', 'Counter Periodic Event Offset'),
        ('CounterResetPeriod', 'Counter Reset Period'),
        ('AnalogPeriodicEventRate', 'Analog Periodic Event Rate'),
        ('AnalogPeriodicEventOffset', 'Analog Periodic Event Offset'),
        ('SystemDataReference', 'System Data Reference'),
        ('EdgeApplicationAccess', 'Enable Edge Application Access'),
        ('DataLoggingEnableLogging', 'Data Logging Enabled'),
        ('DataLoggingLogFileName', 'Data Log Name'),
        ('DataLoggingEventAnalogDeviation', 'Data Log Analog Event - Deviation'),
        ('DataLoggingEventAnalogAlerts', 'Data Log Analog Event - Alerts'),
        ('DataLoggingEventAnalogOutOfRange', 'Data Log Analog Event - Out of Range'),
        ('DataLoggingEventAnalogPeriodic', 'Data Log Analog Event - Periodic'),
        ('DataLoggingEventAnalogObjectQuality', 'Data Log Analog Event - Object Quality Change'),
        ('DataLoggingEventAnalogLogic', 'Data Log Analog Event - Logic'),
        ('DataLoggingEventDigitalPeriodic', 'Data Log Digital Event - Periodic'),
        ('DataLoggingEventDigitalObjectQuality', 'Data Log Digital Event - Object Quality Change'),
        ('DataLoggingEventDigitalLogic', 'Data Log Digital Event - Logic'),
        ('DataLoggingEventDigitalChangeOfState', 'Data Log Digital Event - Change of State'),
        ('DataLoggingEventCounterDeviation', 'Data Log Counter Event - Deviation'),
        ('DataLoggingEventCounterHighLimit', 'Data Log Counter Event - High Limit'),
        ('DataLoggingEventCounterPeriodic', 'Data Log Counter Event - Periodic'),
        ('DataLoggingEventCounterObjectQuality', 'Data Log Counter Event - Object Quality Change'),
        ('DataLoggingEventCounterLogic', 'Data Log Counter Event - Logic'),
        ('DigitalPeriodicEventRate', 'Digital Periodic Event Rate'),
        ('DigitalPeriodicEventOffset', 'Digital Periodic Event Offset'),
        ('StringMaxLength', 'Maximum String Length'),
        ('EroeEnabled', 'EROE Export'),
        ('EdgeApplicationAccessOption', 'Edge Application Access'),
    )),
    ('(3) Physical IO', (
        ('ModuleId', 'Module Id'),
        ('ModuleName', 'Name'),
        ('ModuleType', 'Type'),
        ('Address', 'Address'),
        ('InputFilter', 'Input Filter'),
        ('Averaging', 'AI Smoothing'),
        ('SamplingRate', 'AI Filtering'),
        ('AiFilteringExtended', 'AI Filtering Extended'),
        ('LineFrequency', 'Line Frequency'),
        ('OutputType', 'AO Output Type'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(4) Physical IO Channels', (
        ('ModuleId', 'Module Id'),
        ('ModuleType', 'Module Type'),
        ('Channel', 'Channel'),
        ('ChannelType', 'Type'),
        ('InputType', 'Input Type'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(5) DNP3 Controlling Station De', (
        ('DeviceSequenceId', 'Device Sequence Id'),
        ('DeviceName', 'Device Name'),
        ('DeviceType', 'Device Type'),
        ('DeviceAddress', 'Device Address'),
        ('SerialPort', 'Serial Port'),
        ('PollingType', 'Polling Type'),
        ('PollRate1', 'Poll Rate 1'),
        ('PollRate2', 'Poll Rate 2'),
        ('PollRate3', 'Poll Rate 3'),
        ('PollRate4', 'Poll Rate 4'),
        ('PollLimit', 'Poll Limit'),
        ('AppTimeout', 'Application Timeout(s)'),
        ('HealthPollRate', 'Health Poll Rate'),
        ('HealthPollType', 'Health Poll Type'),
        ('MultiFragmentRespose', 'Multiple Fragment Response'),
        ('SetTime', 'Set Time'),
    )),
    ('(6) DNP3 Controlling Station Po', (
        ('RemoteDeviceId', 'Remote Device Sequence Id'),
        ('RemoteDeviceName', 'Remote Device'),
        ('RemotePointType', 'Remote Point Type'),
        ('RemotePointNumber', 'Remote Point Number'),
        ('LocalPointQuantity', 'Local Point Quantity'),
        ('RemotePointSequenceId', 'Remote Point Sequence Id'),
    )),
    ('(7) DNP3 Routing', (
        ('SourcePort', 'Source Port'),
        ('SourceStart', 'Source Start'),
        ('SourceEnd', 'Source End'),
        ('DestinationStart', 'Destination Start'),
        ('DestinationEnd', 'Destination End'),
        ('DestinationPort', 'Destination Port'),
        ('ConnectNumber', 'Connect Number'),
        ('RoutingStatus', 'Routing Status'),
    )),
    ('(8) IP Routing', (
        ('DestinationIpAddr', 'Destination IP Address'),
        ('SubnetMask', 'Subnet Mask'),
        ('DestinationPort', 'Destination Port'),
        ('GatewayIpAddr', 'Gateway IP Address'),
        ('Metric', 'Metric'),
    )),
    ('(9) Modbus Server Devices', (
        ('DeviceSequenceId', 'Device Sequence Id'),
        ('DeviceName', 'Device Name'),
        ('DeviceType', 'Device Type'),
        ('UnitIdentifier', 'Unit Identifier'),
        ('SerialPort', 'SCADAPack Serial Port'),
        ('IpAddress', 'IP Address'),
        ('DeviceListenPort', 'Device Listen Port'),
        ('RegisterAddressing', 'Register Addressing'),
        ('DefaultScanRate', 'Default Scan Rate'),
        ('RequestTimeoutTolerance', 'Maximum Consecutive Timeouts'),
        ('Timeout', 'Timeout'),
        ('WriteCoils', 'Write Coils'),
        ('WriteHoldingRegisters', 'Write Holding Registers'),
        ('ModbusByteOrder', 'Modbus Byte Order'),
        ('ModbusBitOrder', 'Modbus Bit Order'),
        ('HealthScanRate', 'Health Scan Rate'),
        ('RedundancyMonitoring', 'Enable Redundancy Monitoring'),
    )),
    ('(10) Modbus Scanners', (
        ('DeviceSequenceId', 'Server Device Sequence Id'),
        ('DeviceName', 'Modbus Server Device'),
        ('Operation', 'Operation'),
        ('WriteOutputs', 'Write Outputs'),
        ('OpOfflineDevices', 'Operation for Offline Devices'),
        ('UnsuccessfulWrite', 'Unsuccessful Write Operations'),
        ('ModbusDataType', 'Modbus Data Type'),
        ('RegisterStartAddr', 'Modbus Register Start Address'),
        ('RegisterQuantity', 'Modbus Register Quantity'),
        ('ObjectType', 'Object Type'),
        ('ScanRate', 'Scan Rate'),
        ('Timeout', 'Timeout'),
        ('ScannerSequenceId', 'Modbus Scanner Sequence Id'),
        ('PhysicalOutputs', 'Physical Outputs'),
    )),
    ('(11) DNP3 Controlling Station D', (
        ('DeviceSequenceId', 'Device Sequence Id'),
        ('StatusControlType', 'Status Control Type'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(12) DNP3 Controlling Station P', (
        ('PointSequenceId', 'Remote Point Sequence Id'),
        ('RemotePointNumber', 'Remote Point Number'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(13) Modbus Server Device - Obj', (
        ('DeviceSequenceId', 'Server Device Sequence Id'),
        ('StatusControlType', 'Status Control Type'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(14) Modbus Scanner - Obj', (
        ('PointScannerSequenceId', 'Modbus Scanner Sequence Id'),
        ('ModbusRegisterAddress', 'Modbus Register Address'),
        ('ModbusRegisterAddressBitPosition', 'Register Bit Position'),
        ('ObjSequenceId', 'Object Sequence Id'),
    )),
    ('(16) Modbus Store and Forward', (
        ('IncomingInterface', 'Incoming Interface'),
        ('SlaveStation', 'Server Station'),
        ('ForwardInterface', 'Forward Interface'),
        ('ForwardStation', 'Forward Station'),
        ('ForwardIpAddress', 'Forward IP Address'),
        ('Timeout', 'Timeout'),
        ('EnabledFlag', 'Enabled'),
    )),
    ('(17) RTU Firewall', (
        ('IpAddress', 'Foreign IP Address'),
        ('SubnetMask', 'Subnet Mask'),
        ('Description', 'Description'),
        ('TrafficDirection', 'Traffic Direction'),
        ('PortNumber', 'Port Number'),
        ('Protocol', 'Protocol'),
        ('Dnp3OverTcp', 'DNP3 over TCP'),
        ('Dnp3OverUdp', 'DNP3 over UDP'),
        ('ModbusTcp', 'Modbus/TCP'),
        ('ModbusRtuOverTcp', 'Modbus RTU over TCP'),
        ('ModbusRtuOverUdp', 'Modbus RTU over UDP'),
        ('LogicDebugService', 'Logic Debug Service'),
        ('Telnet', 'Telnet'),
        ('Ftp', 'FTP'),
        ('HartPassThrough', 'HART Pass Through'),
        ('TerminalServerForSerial1', 'Terminal Server for Serial Port 1'),
        ('TerminalServerForSerial2', 'Terminal Server for Serial Port 2'),
        ('TerminalServerForSerial3', 'Terminal Server for Serial Port 3'),
        ('TerminalServerForSerial4', 'Terminal Server for Serial Port 4'),
        ('IcmpPingTraffic', 'ICMP Ping Traffic'),
        ('AllIcmpTraffic', 'All ICMP Traffic'),
        ('CustomService', 'Custom Service'),
        ('Iec608705104', 'IEC 60870-5-104'),
        ('ScadaPackWebServer', 'HTTPS Secure Web Server'),
        ('Ssh', 'SSH (Edge Platform)'),
        ('Cockpit', 'Cockpit'),
        ('Ntp', 'NTP'),
        ('Ldap', 'LDAP'),
        ('Ldaps', 'LDAPS'),
        ('RemoteAccountManagementSsh', 'Remote Account Managenment (SSH)'),
        ('DnsTcp', 'DNS over TCP'),
        ('DnsUdp', 'DNS over UDP'),
        ('SshRtuPlatform', 'SSH (RTU Platform SSH Login, SFTP)'),
        ('Syslog', 'SYSLOG'),
    )),
    ('(18) Serial Ports', (
        ('Port', 'Port Number'),
        ('PortFunction', 'Port Function'),
        ('PortMode', 'Port Mode'),
        ('BaudRate', 'Baud Rate'),
        ('SerialFormat', 'Serial Format'),
        ('DataLinkConfirmMode', 'Data Link Confirm Mode'),
        ('DataLinkRetries', 'Data Link Retries'),
        ('ChannelReceiveTimeout', 'Channel Receive Timeout'),
        ('ModbusAddressingMode', 'Modbus Addressing Mode'),
        ('ModbusSlaveAddress', 'Modbus Server Address'),
        ('EnronModbusEnabled', 'Enron Modbus Enabled'),
        ('EnronModbusAddress', 'Enron Station Address'),
        ('PppIpAddress', 'PPP/TCPIP IP Address'),
        ('PppSubnetMask', 'PPP/TCPIP Subnet Mask'),
        ('PppModemInitString', 'PPP Modem Initialization String'),
        ('PppModemApnString', 'PPP Modem APN String'),
        ('PppModemDialPrefix', 'PPP Modem Dial Prefix'),
        ('TerminalServerPortMode', 'Terminal Server Port Mode'),
        ('TerminalServerTcpPortNumber', 'Terminal Server TCP Port Number'),
        ('TerminalServerIpAddress', 'Terminal Server IP Address'),
        ('TerminalServerTcpListenPortNumber', 'TCP Listen Port Number'),
        ('DialupModemLowPower', 'Dialup Modem Low Power'),
        ('DialupModemInitString', 'Dialup Modem Initialization String'),
        ('DialupModemDialPrefix', 'Dialup Modem Dial Prefix'),
        ('DialupModemMode', 'Dialup Modem Mode'),
    )),
    ('(20) Ethernet Ports', (
        ('Port', 'Port Number'),
        ('IpAddress', 'IP Address'),
        ('SubnetMask', 'Subnet Mask'),
        ('GatewayIpAddress', 'Default Gateway IP Address'),
        ('EnableForwarding', 'Enable Forwarding'),
        ('StandByIpAddress', 'Standby IP Address'),
        ('RtuAIpAddress', 'RTU A IP Address'),
        ('RtuASubnetMask', 'RTU A Subnet Mask'),
        ('RtuBIpAddress', 'RTU B IP Address'),
        ('RtuBSubnetMask', 'RTU B Subnet Mask'),
    )),
    ('(21) Browser Lists', (
        ('BrowserReferenceId', 'Object Browser Reference Id'),
        ('Name', 'Name'),
    )),
    ('(22) Browser Objects', (
        ('ObjectName', 'Object Name'),
        ('ObjectInternalType', 'Internal Type'),
        ('ObjectDisplayFormat', 'Display Format'),
        ('BrowserReferenceId', 'Object Browser Reference Id'),
        ('ObjSequenceId', 'Object Sequence Id'),
        ('ObjectPresetValue', 'Preset Value'),
    )),
    ('(26) Data Logs', (
        ('LogName', 'Data Log Name'),
        ('Location', 'Location'),
    )),
    ('(27) RBAC Local Users', (
        ('Username', 'Username'),
        ('PasswordStatus', 'Password Status'),
        ('PasswordEncryption', 'Password Encryption'),
        ('PasswordAdditionalInfo', 'Password Additional Info'),
        ('PasswordHash', 'Password Hash'),
        ('RoleFirmwareAdministrator', 'Firmware Administrator'),
        ('RoleConfigurationAndOperation', 'Configuration and Operation'),
        ('RoleMeasurementOperator', 'Measurement Operator'),
        ('RoleMeasurementViewer', 'Measurement Viewer'),
        ('RoleEdgeDeveloper', 'Edge Developer'),
        ('RoleWebViewer', 'Web Viewer'),
        ('PermitCertificateBasedUpdate', 'Permit Certificate-Based Update'),
        ('OneTimeUse', 'One-Time Use'),
        ('RoleRemoteAccountManagement', 'Account Management'),
    )),
    ('(28) Legacy DLOG', (
        ('LogId', 'Log ID'),
        ('MaximumRecords', 'Maximum Records'),
        ('NumberFields', 'Number Fields'),
        ('Field1', 'Field 1'),
        ('Field2', 'Field 2'),
        ('Field3', 'Field 3'),
        ('Field4', 'Field 4'),
        ('Field5', 'Field 5'),
        ('Field6', 'Field 6'),
        ('Field7', 'Field 7'),
        ('Field8', 'Field 8'),
    )),
)

# Data rows by sheet: only the fields named are filled; the rest stay blank.
ROWS = {
    "(2) Objects": (
        {"EnableImport": "On <1>", "ObjSequenceId": 0, "ObjName": "DEMO_DI1", "DataType": "Digital <1>",
         "LogicVariableType": "T_SPx70_BOOL <11>", "LogicTask": "MAST <0>", "Comment": "Example digital input",
         "Dnp3PointNumber": 0, "ModbusRegister": 10001, "ModbusDataType": "Discrete <1>"},
        {"EnableImport": "On <1>", "ObjSequenceId": 1, "ObjName": "DEMO_AI1", "DataType": "Analog <2>",
         "LogicVariableType": "T_SPx70_REAL <13>", "LogicTask": "MAST <0>", "Comment": "Example analogue input",
         "Dnp3PointNumber": 0, "ModbusRegister": 30001, "ModbusDataType": "Input Register <3>",
         "AnalogRawMinimum": 0, "AnalogRawMaximum": 10000, "AnalogEngineeringMinimum": 0,
         "AnalogEngineeringMaximum": 100, "DataLoggingEnableLogging": "Enabled <1>",
         "DataLoggingLogFileName": "Demo_Log"},
        {"EnableImport": "On <1>", "ObjSequenceId": 2, "ObjName": "DEMO_DO1", "DataType": "Digital <1>",
         "LogicVariableType": "T_SPx70_BOOL <11>", "LogicTask": "MAST <0>", "Comment": "Example digital output",
         "Dnp3PointNumber": 1, "ModbusRegister": 1, "ModbusDataType": "Coil <0>"},
    ),
    "(3) Physical IO": (
        {"ModuleId": 0, "ModuleName": "SP574", "ModuleType": "SCADAPack 574 <45>", "Address": 0},
    ),
    "(4) Physical IO Channels": (
        {"ModuleId": 0, "ModuleType": "SCADAPack 574 <45>", "Channel": 1, "ChannelType": "DI <1>", "ObjSequenceId": 0},
        {"ModuleId": 0, "ModuleType": "SCADAPack 574 <45>", "Channel": 2, "ChannelType": "AI <3>", "ObjSequenceId": 1},
    ),
    "(5) DNP3 Controlling Station De": (
        {"DeviceSequenceId": 1, "DeviceName": "Demo_DNP3_Outstation", "DeviceType": "DNP3 Device <1>",
         "DeviceAddress": 20, "SerialPort": "Serial 2 <2>", "PollingType": "Background Poll <1>"},
    ),
    "(6) DNP3 Controlling Station Po": (
        {"RemoteDeviceId": 1, "RemoteDeviceName": "Demo_DNP3_Outstation", "RemotePointType": "Digital Input <1>",
         "RemotePointNumber": 1, "LocalPointQuantity": 1, "RemotePointSequenceId": 1},
    ),
    "(9) Modbus Server Devices": (
        {"DeviceSequenceId": 1, "DeviceName": "Demo_Modbus_Server", "DeviceType": "Modbus/TCP <5>",
         "UnitIdentifier": 1, "SerialPort": "Serial 1 <1>", "IpAddress": "192.0.2.50", "DeviceListenPort": 502},
    ),
    "(10) Modbus Scanners": (
        {"DeviceSequenceId": 1, "DeviceName": "Demo_Modbus_Server", "Operation": "Read <0>",
         "ModbusDataType": "Coil <0>", "RegisterStartAddr": 1, "RegisterQuantity": 8, "ObjectType": "Digital <1>",
         "ScannerSequenceId": 1},
    ),
    "(11) DNP3 Controlling Station D": (
        {"DeviceSequenceId": 1, "StatusControlType": "Poll Count <0>", "ObjSequenceId": ""},
    ),
    "(12) DNP3 Controlling Station P": (
        {"PointSequenceId": 1, "RemotePointNumber": 1, "ObjSequenceId": 0},
    ),
    "(13) Modbus Server Device - Obj": (
        {"DeviceSequenceId": 1, "StatusControlType": "Message Count <0>", "ObjSequenceId": ""},
    ),
    "(14) Modbus Scanner - Obj": (
        {"PointScannerSequenceId": 1, "ModbusRegisterAddress": 1, "ModbusRegisterAddressBitPosition": 0,
         "ObjSequenceId": 2},
    ),
    "(18) Serial Ports": (
        {"Port": "Serial1", "PortFunction": "Modbus RTU <1>", "BaudRate": "9600 <9600>"},
    ),
    "(20) Ethernet Ports": (
        {"Port": "Ethernet1", "IpAddress": "192.0.2.10", "SubnetMask": "255.255.255.0",
         "GatewayIpAddress": "0.0.0.0", "EnableForwarding": 0},
        {"Port": "Ethernet2", "IpAddress": "198.51.100.10", "SubnetMask": "255.255.255.0",
         "GatewayIpAddress": "0.0.0.0", "EnableForwarding": 0},
    ),
    "(21) Browser Lists": (
        {"BrowserReferenceId": 0, "Name": "Demo List"},
    ),
    "(22) Browser Objects": (
        {"ObjectName": "DEMO_DI1", "ObjectInternalType": 1, "ObjectDisplayFormat": "BOOL <0>",
         "BrowserReferenceId": 0, "ObjSequenceId": 0},
        {"ObjectName": "DEMO_AI1", "ObjectInternalType": 3, "ObjectDisplayFormat": "REAL <3>",
         "BrowserReferenceId": 0, "ObjSequenceId": 1},
    ),
    "(26) Data Logs": (
        {"LogName": "Demo_Log", "Location": "Internal <0>"},
    ),
}

KEY_VALUE_SHEETS = (
    ("(0) Export Settings", EXPORT_SETTINGS),
    ("(1) Project Settings", PROJECT_SETTINGS),
    ("(19) Parameters", PARAMETERS),
)
SHEET_ORDER = (
    "(0) Export Settings", "(1) Project Settings", *(name for name, _ in TABLES[:16]), "(19) Parameters",
    *(name for name, _ in TABLES[16:]),
)


def write_workbook(path) -> Path:
    """Write the synthetic workbook to ``path`` (an .xls file) and return the path."""
    import xlwt

    path = Path(path)
    book = xlwt.Workbook()
    tables = dict(TABLES)
    key_values = dict(KEY_VALUE_SHEETS)
    for name in SHEET_ORDER:
        sheet = book.add_sheet(name)
        if name in key_values:
            for col, heading in enumerate(("Id", "Label", "Value")):
                sheet.write(0, col, heading)
            for row, values in enumerate(key_values[name], 1):
                for col, value in enumerate(values):
                    sheet.write(row, col, value)
            continue
        columns = tables[name]
        for col, (field, label) in enumerate(columns):
            sheet.write(0, col, label)
            sheet.write(1, col, field)
        for row, values in enumerate(ROWS.get(name, ()), 2):
            unknown = set(values) - {field for field, _ in columns}
            if unknown:
                raise ValueError(f"Unknown fields for {name}: {sorted(unknown)}")
            for col, (field, _) in enumerate(columns):
                sheet.write(row, col, values.get(field, ""))
    book.save(str(path))
    return path


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: make_bulk_edit_workbook.py OUTPUT.xls")
    print(write_workbook(sys.argv[1]))
