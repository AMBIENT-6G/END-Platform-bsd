import argparse
import json
import logging
import queue
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import serial
from luma.core.interface.serial import spi
from luma.core.render import canvas
from luma.oled.device import sh1106

from lora_phy import LoRaTransmitter

SPREADING_FACTOR = 7
BANDWIDTH = 125e3
SAMPLE_RATE = 1e6
PREAMBLE_LENGTH = 8
SYNC_WORD = 0x12
MAX_FRAME_SYMBOLS = (1 << SPREADING_FACTOR) // 2
VISIBLE_MESSAGES = 3

GPIO_PINS = {
    "up": 6,
    "down": 19,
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
    with path.open(encoding="utf-8") as config_file:
        raw: Any = json.load(config_file)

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


def render_screen(device: Any, messages: list[Message], selected: int, status: str) -> None:
    first_visible = max(
        0,
        min(
            selected - VISIBLE_MESSAGES + 1,
            len(messages) - VISIBLE_MESSAGES,
        ),
    )
    with canvas(device) as draw:
        draw.text((0, 0), "Select a message", fill="white")
        draw.text((0, 12), status or "UP/DN select; OK sends", fill="white")

        for row, index in enumerate(
            range(first_visible, min(first_visible + VISIBLE_MESSAGES, len(messages)))
        ):
            y = 26 + row * 12
            label = messages[index].label
            if len(label) > 20:
                label = label[:17] + "..."
            if index == selected:
                draw.rectangle((0, y - 1, 127, y + 10), fill="white", outline="white")
                draw.text((2, y), "> " + label, fill="black")
            else:
                draw.text((2, y), "  " + label, fill="white")


def run_application(config: AppConfig) -> None:
    import RPi.GPIO as GPIO

    actions: queue.Queue[str] = queue.Queue()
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

    GPIO.setmode(GPIO.BCM)
    try:
        for pin in GPIO_PINS.values():
            GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)

        def enqueue_action(pin: int) -> None:
            actions.put(pin_actions[pin])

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

        with serial.Serial(
            port=config.port,
            baudrate=config.baud_rate,
            parity=config.parity,
            stopbits=config.stop_bits,
            timeout=1,
            write_timeout=2,
        ) as connection:
            render_screen(device, config.messages, selected, status)
            while True:
                try:
                    action = actions.get(timeout=0.1)
                except queue.Empty:
                    continue

                if action == "previous":
                    selected = (selected - 1) % len(config.messages)
                    status = ""
                elif action == "next":
                    selected = (selected + 1) % len(config.messages)
                    status = ""
                else:
                    try:
                        symbols = encode_message(config.messages[selected].text)
                        command = ",".join(map(str, symbols)).encode("ascii") + b"\n"
                        written = connection.write(command)
                        connection.flush()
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
                        status = "Send failed; check console"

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
