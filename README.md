# END-Platform Backscatter Demonstrator

This software creates a backscattering demonstrator setup using the [END-Platform](https://github.com/AMBIENT-6G/END-Platform). It runs on a Raspberry Pi Zero and provides a message-selection GUI on the [Waveshare 1.3-inch OLED HAT](https://www.waveshare.com/1.3inch-oled-hat.htm). Selecting a message sends its LoRa symbols to the END-Platform for backscattering.

## Hardware

The setup requires:

- Raspberry Pi Zero and Waveshare 1.3-inch OLED HAT
- [6GEND-MB-1 mainboard with an STM32U031](https://github.com/AMBIENT-6G/END-Platform-6gend-mb1)
- [Multi-load backscatter RF front end](https://github.com/AMBIENT-6G/END-Platform-6gend-rf-db-4)
- [Debug board](https://github.com/AMBIENT-6G/END-Platform-6gend-dbg-db-1)

Connect the debug board's VCOM port to the Raspberry Pi. The Pi communicates with the backscatter board over this serial connection.

## Install

On Raspberry Pi OS, clone this repository and create the Python environment:

```sh
git clone https://github.com/AMBIENT-6G/END-Platform-bsd.git
cd END-Platform-bsd
sudo apt update
sudo apt install -y python3-venv python3-dev
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Follow the following [instructions](https://luma-oled.readthedocs.io/en/latest/software.html) to install the dependencies needed by luma.oled and configure the right user permissions.

## Configure

Edit `config.json`:

- `serial.port` is the debug board's VCOM device (the example uses `/dev/serial0`); set `baud_rate`, `parity`, and `stop_bits` to match the board.
- `messages` is a non-empty list. Each `label` is shown in the GUI, and its corresponding `text` is encoded for transmission.

The Pi-to-board serial link sends only the comma-separated LoRa symbol numbers and a newline, not the original message text. The backscatter board uses those symbol numbers to produce the configured transmission.

## Run as a systemd service

The repository includes [`oled.service`](oled.service). Its paths and `User` are examples for `/home/bsd/END-Platform-bsd`; update them to match your checkout and account. In particular, point `ExecStart` to the virtual environment's `.venv/bin/python` and this repository's `main.py`.

Install and enable the service:

```sh
sudo cp oled.service /etc/systemd/system/oled.service
sudo systemctl daemon-reload
sudo systemctl enable oled.service
sudo systemctl start oled.service
sudo systemctl status oled.service
```

View service logs with `sudo journalctl -u oled.service -f`.

## Contact

**DRAMCO Research Group**  
KU Leuven – Ghent Campus  
Gebroeders De Smetstraat 1  
9000 Ghent  
Belgium

## License

This project is licensed under the GNU General Public License v3.0. See [LICENSE](LICENSE).
