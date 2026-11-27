# Project Outline: BGH_BMO

🌐 **Language:** **English** | [한국어](README_KR.md)

**[Operation and interaction flows (KR)](docs/BMO_OPERATION_PLAN_KR.md)** · **[Expression gallery and behavior (KR)](docs/BMO_EMOTIONS_AND_INTERACTION_KR.md)**

> **Documentation updated: 2026-11-27.** Basic conversation, expressions, captions, photo capture, silent video, both existing music modes, and manual arm actions have user-confirmed field records. The latest candidate adds dialogue recovery, speech-linked arms, IMU reactions, and two singing moods; deployment and physical acceptance remain separate. The latest recorded Pi session is from November 10. [Implementation and field status](docs/BMO_OPERATION_PLAN_KR.md#현재-구현-상태)

**BGH_BMO** is a custom, scaled-up AI companion robot inspired by the character BMO from *Adventure Time*.

After watching [brenpoly's be-more-agent](https://github.com/brenpoly/be-more-agent), I decided to build my own version with a larger screen and a custom internal layout. The chassis was re-engineered into solid CAD geometry to accommodate a **7-inch display**. The initial plan explored a **Raspberry Pi 5 (8GB)** with a **Hailo-10H NPU** for local inference. After local-AI experiments, I removed the accelerator, installed an SSD, and moved conversation to a cloud GPT API with **Fish Audio Aaron** speech. The Pi manages the display, audio, camera, local content, and the RP2040 controller.

---

### Core Objectives & Learning Goals

This project serves as a hands-on physical computing sandbox to master end-to-end hardware and software development:

* **Custom PCB Design & PCBA (KiCad):** Designing a custom front-panel controller using KiCad, routing an onboard MPU6050 IMU chip, and ordering full SMT assembly (PCBA) through PCBWay.
* **Hybrid 3D Modeling (Blender & CAD):** Using Blender to preprocess, repair, and clean complex STL mesh geometries that are otherwise difficult to manipulate natively in solid CAD software.
* **Conversational Human–Robot Interaction:** Connecting cloud-generated replies with a consistent voice, expressions, audio-driven mouth movement, captions, and optional gestures. Local LLM/VLM inference on the Hailo-10H was an earlier experiment; it is not the current conversation path.
* **Edge System Integration:** Orchestrating power delivery (UPS/18650), I2S digital audio, camera vision, dual-servo arm actuation, and sensor processing into a unified embedded enclosure.

---

## ✨ Key Features & Improvements over Original

* **Voice and Character Integration**: GPT-based conversation with Fish Audio Aaron, the approved v13.2 / R10 face, reusable local voice clips, and shared playback timing. The earlier **Hailo-10H AI accelerator (40 TOPS)** plan is retained as development history, not current hardware use.
* **135% Scaled Housing**: Redesigned 3D printable shell accommodating a **7-inch DSI capacitive touch display** (upgraded from 5-inch).
* **Integrated SMT Controller PCB**: A **custom RP2040-Zero carrier board** with an onboard MPU6050 IMU (SMT assembled), 7 tactile buttons, and dual-arm SG90S micro servos. Buttons and manual arm actions have been checked; IMU faults require axis-specific qualification before relative-motion reactions can be enabled.
* **Personal Hub Expansion**: Designed to serve as an edge computing hub, local portfolio host, and a platform for physical computing.

### Expressions and Interaction

The approved face supports six conversation emotions. Listening, thinking, and speaking are activity states layered on the current emotion. The two singing moods are a separate music presentation. The images below are renders of the approved artwork, not photographs of a completed field test.

| Neutral | Happy | Sad |
|:---:|:---:|:---:|
| <img src="docs/images/emotions/neutral.png" alt="Neutral BMO expression" width="240"> | <img src="docs/images/emotions/happy.png" alt="Happy BMO expression" width="240"> | <img src="docs/images/emotions/sad.png" alt="Sad BMO expression" width="240"> |

| Surprised | Angry | Crying |
|:---:|:---:|:---:|
| <img src="docs/images/emotions/surprised.png" alt="Surprised BMO expression" width="240"> | <img src="docs/images/emotions/angry.png" alt="Angry BMO expression" width="240"> | <img src="docs/images/emotions/crying.png" alt="Crying BMO expression" width="240"> |

[View activity states, singing moods, animations, and behavior rules →](docs/BMO_EMOTIONS_AND_INTERACTION_KR.md)

---

# 🏗️ BOM
### 3d printing
- BAMBU LAB x2d
- PLA (BAMBU)

### Hardware
- M2.5 and M3 bolts and nuts
- Raspberry Pi 5 (8GB) – x1

### Electronics
- Raspberry Pi 5 8GB x1
- Raspberry Pi Official Active Cooler – x1
- Raspberry Pi AI HAT+ 2 (Hailo-10H, VLM/GenAI) – x1, earlier test hardware; not used in the current BMO build
- SSD – x1, installed after the accelerator was removed
- 7-inch DSI Capacitive Touch LCD (165 × 100 × 8mm) – x1
- Raspberry Pi Camera Module 3 Wide (IMX708, 120° FOV) – x1
    - 22-pin to 15-pin FPC Camera Cable (for Pi 5 CSI port) – x1
- Geekworm X1203 UPS Shield Board – x1
    - Geekworm X12-A1 4-Cell 18650 Battery Holder Board – x1
    - Samsung 18650 Li-ion Battery (Flat-top, removed shield) – x4
- 5010 PWM 5V Cooling Fan – x1
- MAX98357A Amplifier Module – x1
- 40mm 3W 4Ω Speaker – x1
- 2.54mm Dupont Pin Header / JST-XH 2-pin Connector Kit – x1
- SG90S servo x2
- C Type Charge Cable x1
- Dual USB Male - Female twin ports (USB 30, M3, 0.25cm) x1

### PCB (PCBWAY)
- RP2040-Zero Microcontroller – x1
- 6×6mm Micro Tactile Switch (for D-Pad and Action Buttons) – x 7
- SMT (MPU6050, capacitors, resistors, etc.)

The original parts list is preserved above, including earlier test hardware. Quantities, sponsorship, and actual build cost are tracked separately in the [Korean BOM and cost record](README_KR.md#bom-및-비용).

# 🔗 References & Credits
- Original concept: brenpoly/be-more-agent
- PCBWAY
