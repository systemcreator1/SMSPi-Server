#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Wed Nov 19 15:18:07 2025

@author: l3g0b0y
"""

import serial
import time
import os
import re
from datetime import datetime

# -----------------------------
# RAW MFRC522 DRIVER USING GPIO + SPIDEV
# -----------------------------
import spidev
import RPi.GPIO as GPIO

# MFRC522 Registers
CommandReg = 0x01
FIFODataReg = 0x09
FIFOLevelReg = 0x0A
BitFramingReg = 0x0D
ControlReg = 0x0C
ErrorReg = 0x06
Status2Reg = 0x08
ModeReg = 0x11
TxControlReg = 0x14

PCD_IDLE       = 0x00
PCD_TRANSCEIVE = 0x0C

PICC_REQIDL    = 0x26
PICC_ANTICOLL  = 0x93


class MFRC522:
    def __init__(self, rst_pin=25, bus=0, device=0):
        self.rst_pin = rst_pin

        GPIO.setmode(GPIO.BCM)
        GPIO.setup(self.rst_pin, GPIO.OUT)
        GPIO.output(self.rst_pin, 1)

        self.spi = spidev.SpiDev()
        self.spi.open(bus, device)
        self.spi.max_speed_hz = 1000000

        self.init()

    def reset(self):
        self.write_reg(CommandReg, 0x0F)

    def write_reg(self, reg, val):
        self.spi.xfer([((reg << 1) & 0x7E), val])

    def read_reg(self, reg):
        val = self.spi.xfer([((reg << 1) & 0x7E) | 0x80, 0])
        return val[1]

    def set_bit_mask(self, reg, mask):
        self.write_reg(reg, self.read_reg(reg) | mask)

    def clear_bit_mask(self, reg, mask):
        self.write_reg(reg, self.read_reg(reg) & (~mask))

    def init(self):
        self.reset()
        self.write_reg(TxControlReg, 0x83)
        self.write_reg(ModeReg, 0x3D)

    def request(self):
        self.write_reg(BitFramingReg, 0x07)
        return self.card_write(PCD_TRANSCEIVE, [PICC_REQIDL])

    def anticoll(self):
        self.write_reg(BitFramingReg, 0x00)
        return self.card_write(PCD_TRANSCEIVE, [PICC_ANTICOLL, 0x20])

    def card_write(self, command, send_data):
        self.write_reg(CommandReg, PCD_IDLE)
        self.write_reg(FIFOLevelReg, 0x80)

        for c in send_data:
            self.write_reg(FIFODataReg, c)

        self.write_reg(CommandReg, command)

        if command == PCD_TRANSCEIVE:
            self.set_bit_mask(BitFramingReg, 0x80)

        i = 2000
        while True:
            n = self.read_reg(0x04)
            i -= 1
            if not (i != 0 and not (n & 0x01) and not (n & 0x30)):
                break

        self.clear_bit_mask(BitFramingReg, 0x80)

        if i == 0:
            return None

        data = []
        length = self.read_reg(FIFOLevelReg)

        for _ in range(length):
            data.append(self.read_reg(FIFODataReg))

        return data

    def scan_uid(self):
        if self.request() is None:
            return None

        uid = self.anticoll()
        if uid:
            return uid[0:5]  # return 5-byte UID
        return None


# -----------------------
# INITIALIZE RFID
# -----------------------
rfid = MFRC522()


def wait_for_rfid():
    print("Waiting for RFID scan to confirm log...")
    while True:
        uid = rfid.scan_uid()
        if uid:
            uid_hex = "".join("{:02X}".format(x) for x in uid)
            print("RFID Tag:", uid_hex)
            return uid_hex
        time.sleep(0.15)




# -----------------------------
# GSM SMS SYSTEM (UNCHANGED)
# -----------------------------
gsm = serial.Serial("/dev/serial0", 9600, timeout=1)

def send_cmd(cmd, wait=1):
    gsm.write((cmd + "\r\n").encode())
    time.sleep(wait)
    return gsm.read_all().decode()

def send_sms(number, text):
    gsm.write(f'AT+CMGS="{number}"\r\n'.encode())
    time.sleep(1)
    gsm.write(text.encode())
    gsm.write(bytes([26]))
    time.sleep(3)
    print("Sent SMS to", number)


# Initialize GSM
send_cmd("AT")
send_cmd("AT+CMGF=1")
send_cmd("AT+CNMI=1,2,0,0,0")


# -----------------------------
# FILE + LOG STORAGE
# -----------------------------
FILE_DIR = "/home/pi/sms_files"
LOG_DIR  = "/home/pi/sms_logs"

os.makedirs(FILE_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

chunks = {}
totals = {}


def create_log(filename, rfid_uid):
    log_path = os.path.join(LOG_DIR, f"{filename}.log")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with open(log_path, "w") as f:
        f.write(f"filename: {filename}\n")
        f.write(f"rfid_uid: {rfid_uid}\n")
        f.write(f"timestamp: {now}\n")

    print("Log saved:", log_path)


# -----------------------------
# SMS FILE PROCESSOR (UNCHANGED)
# -----------------------------
def process_sms(sender, text):

    if not text.startswith("FILE:"):
        print("Regular SMS:", text)
        return

    try:
        _, filename, chunkinfo, data = text.split(":", 3)
        chunk_no, total = map(int, chunkinfo.split("/"))

        if filename not in chunks:
            chunks[filename] = {}
            totals[filename] = total

        chunks[filename][chunk_no] = data

        print(f"Received chunk {chunk_no}/{total} of {filename}")
        send_sms(sender, f"Ack: chunk {chunk_no}/{total} received")

        if len(chunks[filename]) == total:
            print(f"All chunks for {filename} received.")

            # WAIT FOR RFID before saving & logging
            user_uid = wait_for_rfid()

            full_data = "".join(chunks[filename][i] for i in range(1, total+1))

            path = os.path.join(FILE_DIR, filename)
            with open(path, "w") as f:
                f.write(full_data)

            print("File saved:", path)
            create_log(filename, user_uid)

            send_sms(sender, f"File '{filename}' saved & logged by RFID UID {user_uid}")

    except Exception as e:
        print("Error:", e)



# -----------------------------
# MAIN LOOP
# -----------------------------
print("System ready: SMS + RFID active.")

while True:
    line = gsm.readline().decode().strip()

    if "+CMT:" in line:
        match = re.search(r'\"(\+?\d+)\"', line)
        sender = match.group(1)

        msg = gsm.readline().decode().strip()

        print("\nNew SMS from", sender)
        print("Content:", msg)

        process_sms(sender, msg)
