# Laboratory hardware

- lab_stack/: the team-supplied code from Mobilink.zip, imported byte-for-byte (34 relevant files), excluding local virtual environments, IDE and OS metadata, and the redundant app_config_obu copy.py.
- vehicle_adapter.py: supervised dry-run / GPIO traction adapter, using the supplied pin mapping and 100 Hz PWM.
- Read docs/CAMERA_HARDWARE.md before using physical hardware.

The original C-ITS stack is isolated and not launched by the dashboard. It uses UDP multicast and is not interchangeable with the TCP protocol. Some original applications are incomplete; the original motor code contains an invalid standby reference and defaults to Raspberry Pi mode. It is retained for reference, not automatically executed. Use the new adapter for bounded tests. No physical or radio verification has been performed.
