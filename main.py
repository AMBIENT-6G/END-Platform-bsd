"""Raspberry Pi Zero GUI for selecting messages to backscatter via END-Platform.

The selected message is encoded as LoRa symbols and sent over the debug
board's serial VCOM connection.

License: GNU General Public License v3.0 (GPL-3.0-only); see LICENSE.
"""

import argparse
import json
import logging
import queue
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import RPi.GPIO as GPIO
import serial
from luma.core.interface.serial import spi
from luma.core.render import canvas
from luma.oled.device import sh1106

from lora_phy import LoRaTransmitter

# LoRa PHY settings. Make sure these match with the backscatter firmware.
SPREADING_FACTOR = 7
BANDWIDTH = 125e3
SAMPLE_RATE = 1e6
PREAMBLE_LENGTH = 8
SYNC_WORD = 0x12
MAX_FRAME_SYMBOLS = (1 << SPREADING_FACTOR) // 2

# Display settings
VISIBLE_MESSAGES = 4
TEXT_SPACING = 12
INACTIVITY_TIMEOUT_SECONDS = 5 * 60

# GPIO Pin connections for the buttons.
GPIO_PINS = {
    "up": 19,
    "down": 6,
    "left": 5,
    "right": 26,
    "select": 13,
    "key1": 21,
    "key2": 20,
    "key3": 16,
}


@dataclass(frozen=True)
class Message:
    label: str
    text: str


@dataclass(frozen=True)
class AppConfig:
    port: str
    baud_rate: int
    parity: str
    stop_bits: float
    messages: list[Message]


def load_config(path: Path) -> AppConfig:
    """Load the configuration JSON file.
    
    The configuration file must contain a "serial" dict with the following parameters:
        'port': Serial port to which the MCU is connected.
        'baud_rate'
        'parity': Y or N
        'stop_bits': Amount of stop bits to use. (1, 1.5, 2)

    Secondly it must contain a "messages" list of dicts where each dict has the following keys:
        'label': This is shown in the GUI for the user to select.
        'text': The actual message being sent over LoRa.
    
    Arguments
    ----------
    path: A path to the configuration file.

    Returns
    -------
    AppConfig class instantiation with all the loaded configuration parameters as class members.
    """
    with path.open(encoding="utf-8") as config_file:
        raw = json.load(config_file)

    if not isinstance(raw, dict):
        raise ValueError("The configuration root must be a JSON object.")

    serial_config = raw.get("serial")
    if not isinstance(serial_config, dict):
        raise ValueError("Configuration must contain a 'serial' object.")

    port = serial_config.get("port")
    baud_rate = serial_config.get("baud_rate")
    parity = serial_config.get("parity")
    stop_bits = serial_config.get("stop_bits")
    if not isinstance(port, str) or not port.strip():
        raise ValueError("'serial.port' must be a non-empty string.")
    if isinstance(baud_rate, bool) or not isinstance(baud_rate, int) or baud_rate <= 0:
        raise ValueError("'serial.baud_rate' must be a positive integer.")
    if not isinstance(parity, str) or parity.upper() not in {"N", "E", "O", "M", "S"}:
        raise ValueError("'serial.parity' must be N, E, O, M, or S.")
    if (
        isinstance(stop_bits, bool)
        or not isinstance(stop_bits, (int, float))
        or stop_bits not in {1, 1.5, 2}
    ):
        raise ValueError("'serial.stop_bits' must be 1, 1.5, or 2.")

    raw_messages = raw.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raise ValueError("'messages' must be a non-empty list.")

    messages = []
    for index, item in enumerate(raw_messages):
        if not isinstance(item, dict):
            raise ValueError(f"Message {index + 1} must be a JSON object.")
        label = item.get("label")
        text = item.get("text")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"Message {index + 1} needs a non-empty 'label'.")
        if not isinstance(text, str) or not text:
            raise ValueError(f"Message {index + 1} needs non-empty 'text'.")
        messages.append(Message(label=label, text=text))

    return AppConfig(
        port=port.strip(),
        baud_rate=baud_rate,
        parity=parity.upper(),
        stop_bits=float(stop_bits),
        messages=messages,
    )


def encode_message(text: str) -> list[int]:
    """Encode the given text message into a valid LoRa frame.
    
    The given text messages is encoded in a valid LoRa frame and the symbol numbers are returned in a list.
    
    Arguments
    ---------
    text: The text message to encode.
    
    Returns
    -------
    List of integer symbol numbers to be transmitted.
    """
    transmitter = LoRaTransmitter(
        SPREADING_FACTOR,
        BANDWIDTH,
        SAMPLE_RATE,
        preamble_len=PREAMBLE_LENGTH,
    )
    payload = np.frombuffer(text.encode("utf-8"), dtype=np.uint8)
    data_symbols = [int(symbol) for symbol in transmitter.encode(payload)]

    frame_symbols = [0] * PREAMBLE_LENGTH
    frame_symbols.extend([(SYNC_WORD >> 4) * 8, (SYNC_WORD & 0x0F) * 8])
    frame_symbols.extend(
        [2**SPREADING_FACTOR, 2**SPREADING_FACTOR, (2**SPREADING_FACTOR) + 1]
    )
    frame_symbols.extend(data_symbols)

    if len(frame_symbols) > MAX_FRAME_SYMBOLS:
        raise ValueError(
            f"Encoded message has {len(frame_symbols)} symbols; "
            f"the microcontroller accepts at most {MAX_FRAME_SYMBOLS}."
        )
    return frame_symbols


def render_screen(device: sh1106, messages: list[Message], selected: int, status: str) -> None:
    """Render the GUI on the screen.
    
    Parameters
    ----------
    device: sh1106 device on which to render the GUI.
    messages: List of messages to display on the screen.
    selected: Index of the message in the `messages` list which is currently selected.
    status: A status message which can be displayed at the top of the screen. "" when unused.
    """
    # Which is the first visible message in the list of possible messages.
    first_visible = max(
        0,
        min(
            selected - VISIBLE_MESSAGES + 1,
            len(messages) - VISIBLE_MESSAGES,
        ),
    )
    with canvas(device) as draw:
        # Either draw the status message or a general call to select a message.
        draw.text((0, 0), status or "Select a message", fill="white")
        draw.line((0, TEXT_SPACING + 1, 127, TEXT_SPACING + 1), fill="white", width=1)

        # Draw all the visible messages on the screen.
        for row, index in enumerate(
            range(first_visible, min(first_visible + VISIBLE_MESSAGES, len(messages)))
        ):
            y = TEXT_SPACING * 1.4 + row * TEXT_SPACING
            label = messages[index].label
            # It is too long to fit on the screen. Truncate.
            if len(label) > 20:
                label = label[:17] + "..."
            # Draw a rectangle over the selected message.
            if index == selected:
                draw.rectangle((0, y, 127, y + 11), fill="white", outline="white")
                draw.text((2, y), "> " + label, fill="black")
            else:
                draw.text((2, y), "  " + label, fill="white")


def run_application(config: AppConfig) -> None:
    # Preformed actions are held in a Queue and are processed FIFO.
    actions: queue.Queue[str] = queue.Queue()
    # Define which keys performs which action.
    pin_actions = {
        GPIO_PINS["up"]: "previous",
        GPIO_PINS["left"]: "previous",
        GPIO_PINS["key2"]: "previous",
        GPIO_PINS["down"]: "next",
        GPIO_PINS["right"]: "next",
        GPIO_PINS["key3"]: "next",
        GPIO_PINS["select"]: "send",
        GPIO_PINS["key1"]: "send",
    }

    # Use BCM pin numbering.
    GPIO.setmode(GPIO.BCM)
    try:
        # All GPIOs are buttons. Configure them as inputs with a pull-up.
        for pin in GPIO_PINS.values():
            GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)

        # Wrapper function for the event callbacks.
        def enqueue_action(pin: int) -> None:
            actions.put(pin_actions[pin])

        # Add event callbacks for all pins at the falling edge (when the buttons is pushed).
        for pin in pin_actions:
            GPIO.add_event_detect(
                pin,
                GPIO.FALLING,
                callback=enqueue_action,
                bouncetime=200,
            )

        display_serial = spi(device=0, port=0)
        device = sh1106(display_serial)
        selected = 0
        status = ""

        # Serial connection to the backscatter MCU.
        with serial.Serial(
            port=config.port,
            baudrate=config.baud_rate,
            parity=config.parity,
            stopbits=config.stop_bits,
            timeout=1,
            write_timeout=2,
        ) as ser:
            # First set up the screen.
            render_screen(device, config.messages, selected, status)
            # Keep the display on for a defined amount of time before clearing it. This avoids burn-in.
            display_is_on = True
            last_activity = time.monotonic()
            # Keep running forever.
            while True:
                # Wait for an action in the queue for as long as the configured display timeout.
                if display_is_on:
                    timeout = max(
                        0.0,
                        INACTIVITY_TIMEOUT_SECONDS - (time.monotonic() - last_activity),
                    )
                    try:
                        action = actions.get(timeout=timeout)
                    except queue.Empty:
                        # No activity. Disable the display.
                        device.hide()
                        display_is_on = False
                        continue
                else:
                    # When the display is off we can wait indefinite.
                    action = actions.get()

                # Timestamp when the last keypress was registered.
                last_activity = time.monotonic()
                # If the keypress was when the display is off, redraw the GUI and don't perform any actions.
                if not display_is_on:
                    device.show()
                    display_is_on = True
                    render_screen(device, config.messages, selected, status)
                    continue

                # Decrement or increment the selected message pointer with rollover.
                # Also clear the status message when selecting a message.
                if action == "previous":
                    selected = (selected - 1) % len(config.messages)
                    status = ""
                elif action == "next":
                    selected = (selected + 1) % len(config.messages)
                    status = ""
                elif action == "send":
                    try:
                        symbols = encode_message(config.messages[selected].text)
                        command = ",".join(map(str, symbols)).encode("ascii") + b"\n"
                        written = ser.write(command)
                        ser.flush()
                        if written != len(command):
                            raise serial.SerialException(
                                f"Only wrote {written} of {len(command)} bytes."
                            )
                        status = "Message sent"
                        logging.info(
                            "Sent %r as %d symbols",
                            config.messages[selected].label,
                            len(symbols),
                        )
                    except (ValueError, serial.SerialException):
                        logging.exception(
                            "Could not send message %r",
                            config.messages[selected].label,
                        )
                        status = "Send failed; check logs"

                render_screen(device, config.messages, selected, status)
    finally:
        GPIO.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Select and send LoRa messages.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).with_name("config.json"),
        help="Path to the JSON configuration file.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    config = load_config(args.config)
    run_application(config)


if __name__ == "__main__":
    main()
