import socket
import ssl
import time

import psutil

import config


def ports():
    if not config.LISTENING_PORTS:
        return []
    connections = psutil.net_connections(kind="tcp")
    listening = {c.laddr.port for c in connections if c.status == psutil.CONN_LISTEN}
    return [{"port": port, "listening": port in listening} for port in config.LISTENING_PORTS]


def certificates():
    if not config.SSL_DOMAINS:
        return []
    context = ssl.create_default_context()
    results = []
    for host in config.SSL_DOMAINS:
        try:
            with socket.create_connection((host, 443), timeout=5) as sock:
                with context.wrap_socket(sock, server_hostname=host) as conn:
                    expiry = ssl.cert_time_to_seconds(conn.getpeercert()["notAfter"])
            remaining = expiry - time.time()
            days = int(remaining // 86400)
            severity = "warning" if remaining <= config.SSL_EXPIRY_WARNING_DAYS * 86400 else "normal"
            detail = f"{days} days left" if days else "Less than one day left"
        except ssl.SSLCertVerificationError as error:
            severity = "critical"
            detail = "Certificate expired" if error.verify_code == 10 else "Certificate invalid"
        except (OSError, KeyError, ValueError):
            severity, detail = "warning", "Certificate check failed"
        results.append(dict(host=host, severity=severity, detail=detail))
    return results
