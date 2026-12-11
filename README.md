# BIZON GPU Thermal Monitor

A live, read-only dashboard for NVIDIA GPUs on Linux. It samples each card every two seconds and keeps 15 minutes of history. Use it to see which GPU is hottest, whether thermal slowdown occurred, and how GPU and memory clocks change under load.

## Install on the GPU workstation

You need Linux with systemd 240 or newer, Python 3.8 or newer, Git, and a working NVIDIA driver. The installer also uses Bash, GNU coreutils, and the util-linux flock command, which are standard on Ubuntu. The installer uses the system Python and the driver's `nvidia-smi`. The dashboard needs no Python packages or frontend build. It has been tested on Ubuntu 24.04 LTS with an NVIDIA RTX PRO 6000 Blackwell Server Edition and NVIDIA driver 620.70.10.

1. Open a terminal **on the GPU workstation** and confirm that the driver lists your cards.

   ```sh
   nvidia-smi -L
   ```

2. Download and install the monitor.

   ```sh
   git clone https://github.com/Gimel12/bizon-gpu-thermal-monitor.git
   cd bizon-gpu-thermal-monitor
   sudo ./install.sh
   ```

3. In a browser on the workstation, open **[http://127.0.0.1:8765](http://127.0.0.1:8765)**. The collector and web service start automatically after a reboot.

## View it from your laptop

On your **laptop**, replace `your-user@gpu-host` with your workstation's SSH login and run the following command.

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 your-user@gpu-host
```

Keep that terminal open and visit **[http://127.0.0.1:8765](http://127.0.0.1:8765)** on the laptop. Press Ctrl+C in the terminal to close the tunnel. If port 8765 is already in use on the laptop, change the first `8765` to `8766` and open `http://127.0.0.1:8766`.

## Understand the readings

| Reading | What it shows |
| --- | --- |
| GPU average and die hotspot | Average GPU temperature and, on supported cards, the hottest reported point on the die. |
| VRAM | The driver's memory temperature when available. On the tested RTX PRO 6000 Blackwell Server Edition, the reader can fall back to the hottest valid GDDR7 chip reading. |
| GPU clock and VRAM clock | Current graphics and memory clocks in MHz. |
| Power and load | Board power in watts and GPU utilization. |
| Thermal slowdown | The current driver flags and recent increases in software or hardware thermal slowdown counters. A brief event can appear as recent even after the active flag clears. |

In **Sensor history**, choose a reading, a GPU, and a 1-, 5-, or 15-minute window. History accumulates while the web service is running and starts again when it restarts.

Physical slot labels depend on what the motherboard exposes to Linux. If a label is unavailable, the monitor uses the full PCI address. PCI addresses can change after a hardware move. Use the **GPU serial number** to follow a card across boots.

Sensor support varies by GPU and driver. A dash means a reading is unavailable. Die hotspot and the GDDR7 fallback have been validated for PCI device ID `10de:2bb5`. The system collector runs as root for those sensor reads. The web service runs as an unprivileged systemd user. The program only reads telemetry.

## Optional access from a trusted LAN

The default listener is local to the workstation. For a direct LAN connection, choose the workstation's LAN IPv4 address and the subnet allowed to connect. The dashboard serves telemetry over HTTP without a login. Use the SSH tunnel on untrusted networks.

Run `sudo systemctl edit bizon-gpu-thermals-web.service` and enter the following example, substituting the workstation's actual address and trusted subnet.

```ini
[Service]
Environment=BIZON_BIND=192.168.50.10
IPAddressAllow=192.168.50.0/24
```

Run `sudo systemctl restart bizon-gpu-thermals-web.service`. On that LAN, open `http://192.168.50.10:8765` using the address you configured. If a host firewall is in use, it must permit TCP port 8765 from the intended clients.

## Troubleshooting

If the page does not open, check both services on the GPU workstation.

```sh
systemctl status bizon-gpu-thermals-collector.service bizon-gpu-thermals-web.service --no-pager
sudo journalctl -u bizon-gpu-thermals-collector.service -u bizon-gpu-thermals-web.service -n 50 --no-pager
```

If the page opens but readings are missing, compare what the driver and the collector can see.

```sh
nvidia-smi -L
sudo /usr/bin/python3 -I /opt/bizon-gpu-thermals/collector.py --once
```

Basic readings come from `nvidia-smi`. Additional sensors depend on the driver's `libnvidia-api.so.1` and on support for the particular GPU. For a programmatic view of live data and recent history, the local endpoint is `http://127.0.0.1:8765/api/telemetry`.

## Update or uninstall

To update an installation made with this guide, run the following in the cloned repository. Local systemd drop-ins are preserved.

```sh
git pull --ff-only
sudo ./install.sh
```

To uninstall, stop the services and remove the installed application and packaged units.

```sh
sudo systemctl disable --now bizon-gpu-thermals-web.service bizon-gpu-thermals-collector.service
sudo rm -f /usr/local/lib/systemd/system/bizon-gpu-thermals-web.service /usr/local/lib/systemd/system/bizon-gpu-thermals-collector.service
sudo rm -rf /opt/bizon-gpu-thermals
sudo systemctl daemon-reload
```

## Sensor implementation credits

The optional NVIDIA temperature reader uses thermal-channel information documented by LACT and Blackwell sensor information documented by NVIDIA GPU Sensor Tools. Their MIT notices are included in this repository. [LACT](https://github.com/ilya-zlobintsev/LACT) · [NVIDIA GPU Sensor Tools](https://github.com/philipl/nvidia-gpu-sensors) · [Third-party notices](notices/)
