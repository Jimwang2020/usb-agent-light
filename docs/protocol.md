# Hardware protocol

## Scope

These notes describe two physically tested units of one CH340 USB three-color tower-light model. They are not a generic specification for every CH340 device or every lamp with a similar enclosure.

| Field | Verified value |
|---|---|
| USB identity | VID `0x1A86`, PID `0x7523` (`USB Serial`) |
| Serial | `4800` baud, 8 data bits, no parity, 1 stop bit (`8N1`) |
| Station | `01` |
| Function | `06` (write single register) |
| Direct-control register | `00C2` |
| Checksum | Modbus RTU CRC16, low byte first |
| Success response | Exact echo of the 8-byte request, including CRC |

## Direct-control frames

Frame layout:

```text
station | 06 | 00 | C2 | value high | value low | CRC low | CRC high
```

| Value | Behavior | Complete frame |
|---|---|---|
| `0011` | Red steady | `01 06 00 C2 00 11 E8 3A` |
| `0012` | Yellow steady | `01 06 00 C2 00 12 A8 3B` |
| `0013` | Green steady | `01 06 00 C2 00 13 69 FB` |
| `0031` | Red fast blink | `01 06 00 C2 00 31 E9 E2` |
| `0022` | Yellow slow blink | `01 06 00 C2 00 22 A8 2F` |
| `0061` | Lamp and buzzer off | `01 06 00 C2 00 61 E9 DE` |

The CLI intentionally maps its four public states to `0031`, `0022`, `0013`, and `0061`.

### The `0060` off-command quirk

The accompanying manual listed `0060` as off, but both tested units echoed the command without turning off. `0061` reliably turned off both the lamp and buzzer. The project therefore never uses `0060` as its off command.

## CRC16 example

For the request body `01 10 00 02 00 07`, the CRC bytes are `20 0B`.

The implementation uses initial value `0xFFFF` and reflected polynomial `0xA001`. The low byte is transmitted first. A command is considered successful only after the exact request frame is echoed; a missing or different response is reported as failure.

## Buzzer observations

These values were verified on the same two units but are **not exposed as normal CLI commands**:

| Value | Lamp | Buzzer |
|---|---|---|
| `0014` | Red steady | Continuous |
| `0024` | Red slow blink | One second on, one second off |
| `0034` | Red fast blink | 0.3 seconds on, 0.3 seconds off |
| `0040` | Unchanged | Continuous on |
| `0041` | Unchanged | Off |

Changing lamp color automatically stops the buzzer. The observed tone was approximately 4.8 kHz; no pitch or volume control was found.

## PWM register observations

Function `06`, station `01`:

| Register | Purpose | Observed values |
|---|---|---|
| `0002` / `0003` / `0008` | Blue / green / red PWM | `0–1999`; `07CF` is full brightness |
| `0004` | Lamp enable | `0001` on; `0000` lamp and buzzer off |
| `0005` | Blink interval, units of 100 ms | `0000` continuous; `0001` rapid; `000A` one second |
| `0006` | Buzzer enable | `0001` on; `0000` off |

The device accepted either the correct Modbus CRC or `00 00` in PWM requests and returned a corrected CRC in the echo. This is an observation, not a recommendation to omit checksums.

## Safety rules for contributors

1. Do not send arbitrary values or write unknown registers.
2. Do not assume that a CH340 VID/PID alone identifies this lamp.
3. Refuse ambiguous automatic discovery; require an explicit port when several candidates exist.
4. Verify the echo and bound all serial reads and writes with timeouts.
5. Hardware tests must restore the lamp and buzzer to off in a `finally` path.
6. Document the exact hardware and operating system used for every new verified command.
