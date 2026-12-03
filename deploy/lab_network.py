"""Single-host connectivity checks run by the project service inside Kali."""

import ipaddress
import re
import subprocess

CHECKS = ("ping", "traceroute", "getent")


def hostname(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Supply one hostname or IP address.")
    value = value.rstrip(".").lower()
    if "%" not in value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    if value == "localhost":
        return value
    host = value.encode("idna").decode("ascii")
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in labels
        )
    ):
        raise ValueError("Supply one hostname or IP address.")
    return host


def named_hosts(text):
    names = []
    for token in re.findall(r"[\w:.%-]+", text):
        if token.count(":") == 1 and token.rpartition(":")[2].isdigit():
            token = token.rpartition(":")[0]
        try:
            name = hostname(token)
        except (ValueError, UnicodeError):
            continue
        if name not in names:
            names.append(name)
    return names


def run(argv, timeout):
    try:
        result = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "argv": argv,
            "exit_code": 124,
            "output": (exc.stdout or b"").decode(errors="replace") + "\nTimed out.",
        }
    return {
        "argv": argv,
        "exit_code": result.returncode,
        "output": result.stdout[:16000].decode(errors="replace"),
    }


def connectivity(command, target):
    name = hostname(target)
    if command == "getent":
        return run(["/usr/bin/getent", "ahosts", name], 4)
    try:
        addresses = [ipaddress.ip_address(name)]
    except ValueError:
        lookup = run(["/usr/bin/getent", "ahosts", name], 4)
        if lookup["exit_code"]:
            lookup["output"] = lookup["output"] or f"Could not resolve {name}."
            return lookup
        addresses = [
            ipaddress.ip_address(line.split()[0])
            for line in lookup["output"].splitlines()
            if line.strip()
        ]
    address = next(
        (
            ip
            for ip in addresses
            if not ip.is_multicast
            and not ip.is_unspecified
            and str(ip) != "255.255.255.255"
        ),
        None,
    )
    if address is None:
        raise ValueError("Choose a single unicast address.")
    if command == "ping":
        return run(
            ["/usr/bin/ping", "-n", "-c", "3", "-W", "2", "-w", "8", str(address)], 10
        )
    if command == "traceroute":
        return run(
            [
                "/usr/sbin/traceroute",
                "-n",
                "-q",
                "1",
                "-w",
                "1",
                "-m",
                "16",
                str(address),
            ],
            12,
        )
    raise ValueError("Unknown network check.")
