# 📻 DMR ↔ SvxLink Gateway (UR5KBE)

Шлюз між **BrandMeister DMR** та **SvxLink Reflector** з переспрямуванням 
аудіопотоку через UDP. Замінює стару схему з ALSA loopback (`snd-aloop`) 
на легший UDP-міст без зовнішніх залежностей.

![License](https://img.shields.io/badge/license-MIT-blue)
![Platform](https://img.shields.io/badge/platform-Linux%2FARM64-lightgrey)
![Language](https://img.shields.io/badge/language-Python%203-3776AB)
![DMR](https://img.shields.io/badge/DMR-BrandMeister-orange)
![SvxLink](https://img.shields.io/badge/SvxLink-Reflector-green)

---

## 📋 Можливості

- **DMR ↔ SvxLink Reflector** — повноцінний двосторонній аудіо-міст
- **UDP замість ALSA loopback** — без модуля `snd-aloop`, без XRUN
- **TG Follow daemon** — автоматичне перемикання TX talkgroup на ту, 
  з якої останнього прийшли DMR-аудіо (повернення до home TG через 15 хв)
- **Цілочисельне ресемплювання** — 8 kHz ↔ 16 kHz без FFT
- **VOX-керування keyup** — PTT через USRP keyup, без GPIO
- **Systemd unit-файли** — автозапуск + restart on failure

---

## 🏗 Архітектура

```
                  ┌────────────────────┐
                  │  BrandMeister DMR  │
                  │   master server    │
                  └─────────┬──────────┘
                            │ DMR (UDP 62031)
                            ↓
                  ┌────────────────────┐
                  │   MMDVM_Bridge     │
                  │  (DMR ↔ AMBE TLV)  │
                  └─────────┬──────────┘
                            │ AMBE TLV (UDP 31100/31103)
                            ↓
                  ┌────────────────────┐         ┌─────────────────┐
                  │  Analog_Bridge     │◄────────┤  md380-emu      │
                  │ (AMBE ↔ USRP PCM)  │  AMBE   │  (vocoder emu)  │
                  └─────────┬──────────┘         └─────────────────┘
                            │ USRP PCM 8kHz mono (UDP 34001/32001)
                            ↓
                  ┌────────────────────┐
                  │ usrp_udp_bridge.py │
                  │  (resample 8↔16k)  │
                  └────┬──────────┬────┘
                       │          │
            UDP 34010  │          │  UDP 34011
            (→ Rx1)    │          │  (← Tx1)
                       ↓          ↓
                  ┌────────────────────┐
                  │     SvxLink        │
                  │ SimplexLogic +     │
                  │ ReflectorLogic     │
                  └─────────┬──────────┘
                            │ Reflector protocol (TCP 5300)
                            ↓
                  ┌────────────────────┐
                  │  SvxReflector      │
                  │  greenwave.org.ua  │
                  └────────────────────┘

                  ┌────────────────────┐
                  │   tg_follow.py     │
                  │ (монітор логів     │
                  │  MMDVM_Bridge →    │
                  │  Analog_Bridge)    │
                  └────────────────────┘
```

---

## 📁 Структура проекту

```
dmr-svxlink-gateway/
├── configs/
│   ├── svxlink.conf              # Головний конфіг SvxLink
│   └── node_info.json            # Інфо про вузол для SvxReflector
├── opt/
│   ├── Analog_Bridge/
│   │   └── Analog_Bridge.ini     # Конфіг Analog_Bridge (AMBE↔USRP)
│   └── MMDVM_Bridge/
│       ├── MMDVM_Bridge.ini      # Конфіг MMDVM_Bridge (DMR↔AMBE)
│       └── DVSwitch.ini          # Конфіг DVSwitch
├── scripts/
│   ├── usrp_udp_bridge.py        # UDP-міст USRP↔SvxLink
│   └── tg_follow.py              # Синхронізація TX talkgroup
├── systemd/
│   ├── usrp-udp-bridge.service   # Сервіс UDP-місту
│   └── tg-follow.service         # Сервіс TG-follow
├── .gitignore
├── LICENSE
└── README.md                     # Цей файл
```

---

## 🔧 Компоненти

### 1. MMDVM_Bridge

З'єднується з BrandMeister master (`2551.master.brandmeister.network:62031`), 
приймає DMR-аудіо та конвертує в AMBE TLV-потік.

**Параметри:**
- Callsign: `UR5KBE`
- DMR ID: `2550468`
- Slot 2, Color Code 1
- BrandMeister password — **вкажіть свій** у `Password=`

### 2. Analog_Bridge

Приймає AMBE TLV від MMDVM_Bridge, конвертує в PCM 8kHz моно, 
відправляє через USRP-протокол на UDP 34001.

**Параметри:**
- AMBE ports: 31100 (RX) / 31103 (TX)
- USRP ports: 32001 (RX) / 34001 (TX)
- txTg: `25518` (home talkgroup)
- Використовує md380-emu як vocoder emulator на `127.0.0.1:2470`

### 3. usrp_udp_bridge.py

Python-скрипт — серце шлюзу. Замінює старий ALSA-міст.

**Що робить:**
- Приймає USRP-аудіо (8kHz моно) з Analog_Bridge на порті 34001
- Цілочисельне upsample 8→16kHz (factor 2)
- Відправляє на SvxLink Rx1 (UDP 34010) у форматі 16kHz stereo
- Приймає SvxLink Tx1 (UDP 34011) — 16kHz stereo
- Downsample 16→8kHz + downmix до моно
- Відправляє в Analog_Bridge через USRP на порт 32001 з keyup-керуванням

**Переваги над ALSA loopback:**
- Без модуля `snd-aloop` (не потрібен kernel module)
- Без XRUN-ів при навантаженні
- Низька затримка (<5мс на локалхості)
- Може працювати у LXC-контейнері без `/dev/snd`
- Легко налаштовується через змінні середовища

### 4. tg_follow.py

Демон, який тримає txTg Analog_Bridge синхронізованим з останнім 
DMR talkgroup, з якого прийшло аудіо.

**Логіка:**
1. Tail-ить лог MMDVM_Bridge (`/var/log/mmdvm/MMDVM_Bridge-*.log`)
2. Парсить рядки `received network voice header from X to TG YYYY`
3. Якщо шлюз зараз не передає (TX OFF) — переключає txTg Analog_Bridge
4. Якщо шлюз передає — відкладає переключення до TX OFF
5. Якщо 900с (15 хв) не було RX-аудіо — повертає txTg до `25518` (home)

**Керування Analog_Bridge:** через UDP TLV-команду `txTg=YYYY` 
на порт, знайдений у `/tmp/ABInfo_*.json` (за замовч. 36000).

### 5. SvxLink

Працює з двома логіками:
- **SimplexLogic** — локальний RX/TX через UDP-порти 34010/34011
- **ReflectorLogic** — з'єднання з SvxReflector `svx.greenwave.org.ua:5300`
- Default TG: `255181`
- Identification: `UR5KBE-L`

---

## 🚀 Встановлення

### 1. Встановити DVSwitch

```bash
# Analog_Bridge, MMDVM_Bridge, md380-emu
# Дивіться https://github.com/DVSwitchMLB/
```

### 2. Встановити SvxLink

```bash
# Debian/Ubuntu
sudo apt install svxlink-svxlink svxlink-svxreflector

# Або з джерел: https://github.com/sm0svx/svxlink
```

### 3. Скопіювати конфігурацію

```bash
git clone https://github.com/ruslankozodoy-debug/dmr-svxlink-gateway.git
cd dmr-svxlink-gateway

# SvxLink
sudo cp configs/svxlink.conf /etc/svxlink/svxlink.conf
sudo cp configs/node_info.json /etc/svxlink/node_info.json

# DVSwitch
sudo cp opt/Analog_Bridge/Analog_Bridge.ini /opt/Analog_Bridge/
sudo cp opt/MMDVM_Bridge/MMDVM_Bridge.ini /opt/MMDVM_Bridge/
sudo cp opt/MMDVM_Bridge/DVSwitch.ini /opt/MMDVM_Bridge/

# Scripts
sudo cp scripts/usrp_udp_bridge.py /usr/local/bin/
sudo cp scripts/tg_follow.py /usr/local/bin/
sudo chmod +x /usr/local/bin/usrp_udp_bridge.py /usr/local/bin/tg_follow.py

# Systemd
sudo cp systemd/usrp-udp-bridge.service /etc/systemd/system/
sudo cp systemd/tg-follow.service /etc/systemd/system/
```

### 4. Вказати BrandMeister пароль

```bash
sudo nano /opt/MMDVM_Bridge/MMDVM_Bridge.ini
# Рядок: Password=YOUR_BRANDMEISTER_PASSWORD → ваш пароль з BM SelfCare
```

### 5. Запустити сервіси

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now mmdvm_bridge analog_bridge
sudo systemctl enable --now usrp-udp-bridge tg-follow
sudo systemctl restart svxlink

# Перевірити статус
sudo systemctl status usrp-udp-bridge tg-follow svxlink
```

---

## ⚙️ Налаштування

### Змінні середовища usrp_udp_bridge.py

| Змінна | За замовч. | Опис |
|--------|-----------|------|
| `USRP_LISTEN_HOST` | 127.0.0.1 | Хост прийому USRP |
| `USRP_LISTEN_PORT` | 34001 | Порт прийому USRP (звідки Analog_Bridge шле) |
| `USRP_TARGET_HOST` | 127.0.0.1 | Хост відправки USRP |
| `USRP_TARGET_PORT` | 32001 | Порт відправки USRP (куди Analog_Bridge чекає) |
| `SVX_RX_HOST` | 127.0.0.1 | Хост SvxLink Rx1 |
| `SVX_RX_PORT` | 34010 | Порт SvxLink Rx1 (ми шлемо туди) |
| `SVX_TX_HOST` | 127.0.0.1 | Хост SvxLink Tx1 |
| `SVX_TX_PORT` | 34011 | Порт SvxLink Tx1 (ми слухаємо) |
| `SVX_RATE` | 16000 | Частота SvxLink (має бути кратна 8000) |
| `VOX_THRESH` | 40 | Поріг VOX для keyup (0-32767) |
| `HANG_FRAMES` | 50 | Кількість кадрів hangtime після VOX (20мс кожен) |

### Змінні середовища tg_follow.py

| Змінна | За замовч. | Опис |
|--------|-----------|------|
| `TG_FOLLOW_LOG_DIR` | /var/log/mmdvm | Директорія логів MMDVM_Bridge |
| `TG_FOLLOW_LOG_GLOB` | MMDVM_Bridge-*.log | Pattern логів |
| `TG_FOLLOW_HOST` | 127.0.0.1 | Хост Analog_Bridge |
| `TG_FOLLOW_PORT` | (auto) | Порт Analog_Bridge TLV (з ABInfo_*.json) |
| `TG_FOLLOW_ABINFO` | /tmp/ABInfo_*.json | Path до файлу ABInfo |
| `TG_FOLLOW_DEFAULT` | 25518 | Home talkgroup для revert |
| `TG_FOLLOW_REVERT` | 900 | Таймаут revert у секундах |

### Зміна talkgroup

У `configs/svxlink.conf`:
```ini
[ReflectorLogic]
DEFAULT_TG=255181       # домашній TG для SvxReflector
MONITOR_TGS=255181      # TG для моніторингу
```

У `opt/Analog_Bridge/Analog_Bridge.ini`:
```ini
[AMBE_AUDIO]
txTg = 25518            # домашній TG для DMR
txTs = 2                # timeslot
```

---

## 🔍 Діагностика

### Перевірка аудіопотоку

```bash
# 1. Перевірити що MMDVM_Bridge з'єднаний з BM
sudo journalctl -u mmdvm_bridge -f | grep -i "connected\|dmr"

# 2. Перевірити що Analog_Bridge отримує AMBE
sudo journalctl -u analog_bridge -f | grep -i "ambe\|usrp"

# 3. UDP-міст
sudo journalctl -u usrp-udp-bridge -f
# Має бути: "DMR→Svx: N frames", "Svx→DMR: N frames"

# 4. SvxLink з'єднався з рефлектором
sudo journalctl -u svxlink -f | grep -i "reflector\|connected"
```

### Перевірка TG-follow

```bash
sudo journalctl -u tg-follow -f
# Має бути: "tg_follow: started, txTg=25518, control port=31100"
# При прийомі аудіо: "tg_follow: switch txTg 25518 → 25513"
# При revert: "tg_follow: revert to home TG 25518"
```

### Перевірка портів

```bash
ss -unp | grep -E "34001|32001|34010|34011|31100|31103|62031"
```

Має бути:
- `34001` — usrp_udp_bridge (LISTEN)
- `32001` — Analog_Bridge (LISTEN), usrp_udp_bridge (send)
- `34010` — SvxLink Rx1 (LISTEN), usrp_udp_bridge (send)
- `34011` — usrp_udp_bridge (LISTEN), SvxLink Tx1 (send)
- `31100/31103` — Analog_Bridge / MMDVM_Bridge
- `62031` — MMDVM_Bridge ↔ BrandMeister

---

## 🐞 Усунення несправностей

### Немає аудіо DMR → SvxLink

1. Перевірити що MMDVM_Bridge підключений до BM (`connected to master`)
2. Перевірити Analog_Bridge: `ambeMode = DMR`, порти 31100/31103
3. `sudo tcpdump -i lo -n udp port 34001` — має бути трафік при RX
4. Якщо трафік є — проблема в usrp_udp_bridge.py (логи `journalctl`)

### Немає аудіо SvxLink → DMR

1. Перевірити що SvxLink Tx1 відправляє на UDP 34011
2. `sudo tcpdump -i lo -n udp port 34011`
3. Перевірити VOX: `VOX_THRESH=40` може бути завищеним — зменшіть до 20
4. Перевірити keyup у USRP: `usrpAudio = AUDIO_UNITY`

### TG-follow не перемикає

1. Перевірити що лог MMDVM_Bridge пишеться у `/var/log/mmdvm/`
2. Формат рядків має містити `received network voice header from X to TG YYYY`
3. Перевірити `/tmp/ABInfo_*.json` — має бути `tlv.rx_port`
4. Спробувати вказати порт явно: `Environment=TG_FOLLOW_PORT=31100`

### SvxLink не підключається до рефлектора

1. Перевірити `HOSTS=svx.greenwave.org.ua:5300` — DNS + порт
2. `AUTH_KEY="UR5KBE"` — має співпадати з налаштуваннями рефлектора
3. Брандмауер: порт 5300 TCP outbound

### Висока затримка аудіо

1. Зменшити `JITTER_BUFFER_DELAY` у svxlink.conf
2. Перевірити що `SVX_RATE=16000` (не 48000)
3. Зменшити `HANG_FRAMES` у usrp_udp_bridge (мінімум 10)
4. Перевірити навантаження CPU: `top -p $(pgrep -f usrp_udp_bridge)`

---

## 📊 Споживання ресурсів

На ARM64 (LXC 2 cores, 1GB RAM):
- **usrp_udp_bridge.py**: ~5% CPU, 30MB RAM
- **tg_follow.py**: <1% CPU, 20MB RAM
- **SvxLink**: ~10% CPU, 50MB RAM
- **Analog_Bridge**: ~3% CPU, 30MB RAM
- **MMDVM_Bridge**: ~2% CPU, 30MB RAM
- **md380-emu**: ~8% CPU, 50MB RAM

Сумарно: ~30% CPU, 200MB RAM при активному QSO.

---

## 🔄 Оновлення з ALSA-версії

Якщо у вас працює стара схема з `snd-aloop` + `usrp_alsa_bridge.py`:

1. Зупинити старі сервіси:
   ```bash
   sudo systemctl stop usrp-alsa-bridge svxlink
   sudo modprobe -r snd_aloop
   ```

2. Встановити нові сервіси (див. [Встановлення](#-встановлення))

3. Змінити `AUDIO_DEV` у svxlink.conf з `alsa:...` на `udp:127.0.0.1:34010`

4. Запустити нові сервіси

---

## 📝 Ліцензія

MIT License — використовуйте вільно.

---

## 👤 Автор

**UR5KBE** — DMR ID 2550468
BrandMeister ↔ SvxReflector greenwave.org.ua
Default TG: 25518 / Reflector TG: 255181

---

## 🙏 Подяки

- [DVSwitch](https://github.com/DVSwitchMLB) — Analog_Bridge, MMDVM_Bridge
- [SvxLink](https://github.com/sm0svx/svxlink) — by Tobias Blomberg (SM0SVX)
- [md380-emu](https://github.com/nostar/md380-emu) — DMR AMBE vocoder emulator
- [BrandMeister Network](https://brandmeister.network)
