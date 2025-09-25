#!/usr/bin/env python3
import os, json, struct, datetime
from dotenv import load_dotenv
from pymodbus.client import ModbusTcpClient

# ---------- Load .env ----------
BASE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
load_dotenv(os.path.join(BASE, ".env"))

HOST = os.getenv("MODBUS_HOST", "10.1.0.10")
PORT = int(os.getenv("MODBUS_PORT", "502"))
UID_SDM = int(os.getenv("SDM120_UID", "1"))
UID_XY  = int(os.getenv("XYMD02_UID", "2"))
UID_PM  = int(os.getenv("PM2510_UID", "4"))

def reg2float_be(w0: int, w1: int) -> float:
    """แปลง 2 รีจิสเตอร์เป็น float (big-endian word order)"""
    u32 = (w0 << 16) | w1
    return struct.unpack(">f", u32.to_bytes(4, "big"))[0]

def get_regs_ok(resp):
    return getattr(resp, "registers", None) if resp and not resp.isError() else None

def read_sdm120(cli, uid):
    """SDM120: ค่าอยู่ที่ FC04 (Input Registers) เป็น float 32-bit"""
    cli.unit_id = uid
    V   = get_regs_ok(cli.read_input_registers(0,   count=2))
    I   = get_regs_ok(cli.read_input_registers(6,   count=2))
    P   = get_regs_ok(cli.read_input_registers(12,  count=2))
    PF  = get_regs_ok(cli.read_input_registers(30,  count=2))
    F   = get_regs_ok(cli.read_input_registers(70,  count=2))
    kWh = get_regs_ok(cli.read_input_registers(342, count=2))

    return {
        "voltage_V":        None if not V   else round(reg2float_be(*V),   1),
        "current_A":        None if not I   else round(reg2float_be(*I),   3),
        "active_power_W":   None if not P   else round(reg2float_be(*P),   1),
        "power_factor":     None if not PF  else round(reg2float_be(*PF),  3),
        "frequency_Hz":     None if not F   else round(reg2float_be(*F),   2),
        "energy_kWh":       None if not kWh else round(reg2float_be(*kWh), 3),
    }

def read_xymd02(cli, uid):
    """XY-MD02: FC04, temp/humi เป็นจำนวนเต็ม x10"""
    cli.unit_id = uid
    regs = get_regs_ok(cli.read_input_registers(0, count=2))
    if not regs:
        return {"temperature_C": None, "humidity_RH": None}
    T, H = regs[0]/10.0, regs[1]/10.0
    return {"temperature_C": round(T, 1), "humidity_RH": round(H, 1)}

def read_pm2510(cli, uid):
    """PM2510-0D: FC03 (Holding). 0x0004=PM2.5, 0x0009=PM10 (µg/m³)"""
    cli.unit_id = uid
    r25 = get_regs_ok(cli.read_holding_registers(4, count=1))
    r10 = get_regs_ok(cli.read_holding_registers(9, count=1))
    return {
        "pm25_ugm3": None if not r25 else int(r25[0]),
        "pm10_ugm3": None if not r10 else int(r10[0]),
    }

def pg_dsn_from_env():
    host = os.getenv("PGHOST")
    user = os.getenv("PGUSER")
    pwd  = os.getenv("PGPASSWORD")
    db   = os.getenv("PGDATABASE")
    port = os.getenv("PGPORT", "5432")
    if not all([host, user, pwd, db]):
        return None
    return f"host={host} port={port} dbname={db} user={user} password={pwd}"

def ensure_table(conn):
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS air_readings(
          ts timestamptz PRIMARY KEY DEFAULT now(),
          pm25_ugm3 real, pm10_ugm3 real,
          voltage_v real, current_a real, active_power_w real,
          power_factor real, frequency_hz real, energy_kwh real,
          temperature_c real, humidity_rh real
        );
        """)
        conn.commit()

def main():
    from psycopg import connect   # import lazy เผื่อยังไม่ใช้ PG
    now = datetime.datetime.now(datetime.timezone.utc)

    cli = ModbusTcpClient(HOST, port=PORT, timeout=3)
    ok = cli.connect()
    if not ok:
        print(json.dumps({"ok": False, "error": "cannot_connect_modbus"}))
        return

    try:
        sdm = read_sdm120(cli, UID_SDM)
        xy  = read_xymd02(cli, UID_XY)
        pm  = read_pm2510(cli, UID_PM)

        payload = {
            "ok": True,
            "ts": now.isoformat(),
            "sdm120": sdm,
            "xymd02": xy,
            "pm2510": pm,
        }

        dsn = pg_dsn_from_env()
        if not dsn:
            # ไม่มี DSN → แค่พิมพ์ JSON
            print(json.dumps(payload, ensure_ascii=False))
        else:
            # เขียนเข้า PostgreSQL
            conn = connect(dsn)
            ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute("""
                  INSERT INTO air_readings
                  (pm25_ugm3, pm10_ugm3,
                   voltage_v, current_a, active_power_w, power_factor, frequency_hz, energy_kwh,
                   temperature_c, humidity_rh)
                  VALUES (%(pm25_ugm3)s, %(pm10_ugm3)s,
                          %(voltage_V)s, %(current_A)s, %(active_power_W)s, %(power_factor)s, %(frequency_Hz)s, %(energy_kWh)s,
                          %(temperature_C)s, %(humidity_RH)s)
                """, {
                    **pm,
                    "voltage_V":      sdm["voltage_V"],
                    "current_A":      sdm["current_A"],
                    "active_power_W": sdm["active_power_W"],
                    "power_factor":   sdm["power_factor"],
                    "frequency_Hz":   sdm["frequency_Hz"],
                    "energy_kWh":     sdm["energy_kWh"],
                    "temperature_C":  xy["temperature_C"],
                    "humidity_RH":    xy["humidity_RH"],
                })
                conn.commit()
            conn.close()
            print(json.dumps({"ok": True, "ts": now.isoformat(), "wrote": "postgres"}))
    finally:
        cli.close()

if __name__ == "__main__":
    main()
