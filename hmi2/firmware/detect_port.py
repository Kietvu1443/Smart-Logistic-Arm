"""PlatformIO chạy file này trước khi build. Khi nạp, chọn đúng một cổng CH343 hoặc dừng lại."""
CH343 = "1A86:55D3"


def pick_port(ports, wanted=""):
    """ports: danh sách (tên cổng, hwid). Trả về (cổng, "") hoặc (None, lý do)."""
    found = [name for name, hwid in ports if CH343 in hwid.upper()]
    if wanted:
        return (wanted, "") if wanted in found else (None, f"{wanted} không phải mạch CH343 ({CH343}).")
    if not found:
        return None, "Không thấy mạch CH343. Cắm cáp USB vào cổng UART của board rồi thử lại."
    if len(found) > 1:
        return None, f"Có nhiều mạch CH343: {', '.join(found)}. Rút bớt, chỉ để lại board tay máy."
    return found[0], ""


def main(env, targets):
    import sys
    if "upload" not in targets:
        return
    from serial.tools.list_ports import comports
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    port, why = pick_port([(p.device, p.hwid or "") for p in comports()], env.subst("$UPLOAD_PORT"))
    if port is None:
        print("LỖI: " + why)
        env.Exit(1)
    print(f"Nạp vào {port}. TẮT CÔNG TẮC V+ CỦA SERVO TRƯỚC KHI NẠP.")
    env.Replace(UPLOAD_PORT=port)


if "Import" in globals():
    Import("env")  # noqa: F821
    from SCons.Script import COMMAND_LINE_TARGETS
    main(env, COMMAND_LINE_TARGETS)  # noqa: F821
