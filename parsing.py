import os
import re
import json
from typing import Dict, List, Tuple

import requests
import mysql.connector
from bs4 import BeautifulSoup
from msal import ConfidentialClientApplication


# =========================
# Configuration via environment variables
# =========================
TENANT_ID = os.getenv("AZURE_TENANT_ID", "")
CLIENT_ID = os.getenv("AZURE_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET", "")
MAILBOX = os.getenv("AZURE_MAILBOX", "")  # e.g. user@domain.com

DB_HOST = os.getenv("DB_HOST", "")
DB_USER = os.getenv("DB_USER", "")
DB_PASS = os.getenv("DB_PASS", "")
DB_NAME = os.getenv("DB_NAME", "")

STORE_ATTACHMENT_CONTENT = os.getenv("STORE_ATTACHMENT_CONTENT", "false").lower() == "true"

GRAPH_BASE = "https://graph.microsoft.com/v1.0"


# =========================
# Utilities
# =========================
def clean_unicode_text(text: str) -> str:
    if text is None:
        return ""
    replacements = {
        "❌": "Errors",
        "✗": "Errors",
        "⚠️": "Warnings",
        "▲": "Warnings",
        "✅": "OK",
        "🕒": "",
        "🟥": "",
        "\u00a0": " ",  # non-breaking space
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text.strip()


def get_access_token() -> str:
    app = ConfidentialClientApplication(
        client_id=CLIENT_ID,
        client_credential=CLIENT_SECRET,
        authority=f"https://login.microsoftonline.com/{TENANT_ID}",
    )
    token_response = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
    if "access_token" not in token_response:
        raise RuntimeError(f"Token acquisition failed: {token_response}")
    return token_response["access_token"]


def open_db():
    conn = mysql.connector.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        charset="utf8mb4",
        use_pure=True,
    )
    return conn, conn.cursor()


def insert_kv(cursor, email_id: str, subject: str, key: str, value: str) -> None:
    cursor.execute(
        """
        INSERT INTO email_reports (email_id, subject, report_key, report_value)
        VALUES (%s, %s, %s, %s)
        """,
        (email_id, subject, key, value),
    )


def soup_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    return soup.get_text("\n", strip=True)


def parse_key_value_lines(plain_text: str) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    for line in plain_text.splitlines():
        line = line.strip()
        match = re.match(r"^([^:\n]{2,80}):\s*(.+)$", line)
        if match:
            key = clean_unicode_text(match.group(1))
            val = clean_unicode_text(match.group(2))
            if key and val:
                pairs.append((key, val))
    return pairs


def parse_tables_from_html(html: str) -> List[Dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    tables: List[Dict] = []
    for t_index, table in enumerate(soup.find_all("table"), start=1):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [clean_unicode_text(th.get_text(strip=True)) for th in rows[0].find_all(["th", "td"])]
        data_rows: List[List[str]] = []
        for row in rows[1:]:
            cols = [clean_unicode_text(td.get_text(strip=True)) for td in row.find_all(["td", "th"])]
            data_rows.append(cols)
        tables.append({
            "index": t_index,
            "headers": headers,
            "rows": data_rows,
        })
    return tables


def parse_links_images(html: str) -> Tuple[List[Dict], List[Dict]]:
    soup = BeautifulSoup(html or "", "html.parser")

    links: List[Dict] = []
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        text = clean_unicode_text(a.get_text(strip=True))
        if href or text:
            links.append({"text": text, "href": href})

    images: List[Dict] = []
    for img in soup.find_all("img"):
        src = img.get("src") or ""
        alt = clean_unicode_text(img.get("alt") or "")
        cid = img.get("cid") or img.get("content-id") or ""
        images.append({"src": src, "alt": alt, "cid": cid})

    return links, images


def parse_lists_paragraphs(html: str) -> Tuple[List[str], List[str]]:
    soup = BeautifulSoup(html or "", "html.parser")

    paragraphs: List[str] = []
    for p in soup.find_all("p"):
        text = clean_unicode_text(p.get_text(" ", strip=True))
        if text:
            paragraphs.append(text)

    list_items: List[str] = []
    for li in soup.find_all("li"):
        text = clean_unicode_text(li.get_text(" ", strip=True))
        if text:
            list_items.append(text)

    return paragraphs, list_items


def graph_get(url: str, token: str, prefer_html: bool = True) -> Dict:
    headers = {"Authorization": f"Bearer {token}"}
    if prefer_html:
        headers["Prefer"] = 'outlook.body-content-type="html"'
    response = requests.get(url, headers=headers, timeout=60)
    if response.status_code != 200:
        raise RuntimeError(f"Graph GET failed {response.status_code}: {response.text}")
    return response.json()


def list_recent_messages(token: str, mailbox: str, top: int = 50) -> List[Dict]:
    url = (
        f"{GRAPH_BASE}/users/{mailbox}/messages"
        f"?$top={top}"
        f"&$select=id,subject,from,receivedDateTime,hasAttachments"
        f"&$orderby=receivedDateTime desc"
    )
    data = graph_get(url, token, prefer_html=True)
    return data.get("value", [])


def get_message_detail(token: str, mailbox: str, message_id: str) -> Dict:
    url = (
        f"{GRAPH_BASE}/users/{mailbox}/messages/{message_id}"
        f"?$select=id,subject,from,toRecipients,ccRecipients,bccRecipients,replyTo,receivedDateTime,hasAttachments,body,bodyPreview,internetMessageHeaders"
    )
    return graph_get(url, token, prefer_html=True)


def get_message_attachments(token: str, mailbox: str, message_id: str) -> List[Dict]:
    url = f"{GRAPH_BASE}/users/{mailbox}/messages/{message_id}/attachments?$top=100"
    data = graph_get(url, token, prefer_html=False)
    return data.get("value", [])


def parse_report_summary(body_text: str) -> Dict[str, str]:
    summary_data: Dict[str, str] = {}

    generated_match = re.search(r"Generated:\s*[^\n\d]*(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2})", body_text)
    if generated_match:
        summary_data["generated"] = generated_match.group(1)

    exchange_match = re.search(
        r"Exchange Server Health Check Summary:\s*([^\n]+?)(?=\n|Database Availability|$)",
        body_text,
    )
    if exchange_match:
        summary_data["exchange_server_health_check_summary"] = clean_unicode_text(exchange_match.group(1))

    dag_match = re.search(
        r"Database Availability Group \(DAG\) Health Check Summary:\s*([^\n]+?)(?=\n|🟥|\d\.|$)",
        body_text,
    )
    if dag_match:
        summary_data["database_availability_group_health_check_summary"] = clean_unicode_text(dag_match.group(1))

    return summary_data


def select_latest_target_message(messages: List[Dict]) -> Dict:
    health = [
        m for m in messages
        if "Exchange Health Report" in (m.get("subject") or "")
        and not (m.get("subject") or "").startswith("Undeliverable")
    ]
    if health:
        return health[0]
    return messages[0] if messages else {}


def store_email_every_detail(
    conn,
    cursor,
    message_detail: Dict,
    subject_hint: str = "",
    token: str = "",
    mailbox: str = "",
) -> None:
    email_id = message_detail.get("id", "")
    subject = message_detail.get("subject", subject_hint or "")
    from_addr = (message_detail.get("from", {}) or {}).get("emailAddress", {}) or {}
    received = message_detail.get("receivedDateTime", "")
    has_attachments = bool(message_detail.get("hasAttachments", False))

    def flatten_recipients(key: str) -> List[str]:
        recips = message_detail.get(key, []) or []
        out: List[str] = []
        for r in recips:
            email_address = r.get("emailAddress", {}) or {}
            name = email_address.get("name", "") or ""
            address = email_address.get("address", "") or ""
            if address:
                out.append(f"{name} <{address}>")
        return out

    to_list = flatten_recipients("toRecipients")
    cc_list = flatten_recipients("ccRecipients")
    bcc_list = flatten_recipients("bccRecipients")
    reply_to_list = flatten_recipients("replyTo")

    body = message_detail.get("body", {}) or {}
    content_type = (body.get("contentType") or "html").lower()
    body_html = body.get("content", "")
    body_text = soup_text(body_html)

    headers = message_detail.get("internetMessageHeaders", []) or []

    info_items = [
        ("email_id", email_id),
        ("subject", subject),
        ("from", f"{from_addr.get('name','')} <{from_addr.get('address','')}>").strip(),
        ("receivedDateTime", received),
        ("hasAttachments", str(has_attachments)),
        ("to", "; ".join(to_list)),
        ("cc", "; ".join(cc_list)),
        ("bcc", "; ".join(bcc_list)),
        ("replyTo", "; ".join(reply_to_list)),
        ("body_text", body_text),
        ("body_html", body_html),
        ("body_content_type", content_type),
    ]
    for k, v in info_items:
        insert_kv(cursor, email_id, subject, k, v)

    for h in headers:
        name = clean_unicode_text(h.get("name", ""))
        value = clean_unicode_text(h.get("value", ""))
        if name or value:
            insert_kv(cursor, email_id, subject, f"header:{name}", value)

    summary = parse_report_summary(body_text)
    for k, v in summary.items():
        insert_kv(cursor, email_id, subject, f"summary:{k}", v)

    links, images = parse_links_images(body_html)
    for i, link in enumerate(links, start=1):
        insert_kv(cursor, email_id, subject, f"link_{i}:text", link.get("text", ""))
        insert_kv(cursor, email_id, subject, f"link_{i}:href", link.get("href", ""))

    for i, img in enumerate(images, start=1):
        insert_kv(cursor, email_id, subject, f"image_{i}:src", img.get("src", ""))
        insert_kv(cursor, email_id, subject, f"image_{i}:alt", img.get("alt", ""))
        if img.get("cid"):
            insert_kv(cursor, email_id, subject, f"image_{i}:cid", img.get("cid", ""))

    paragraphs, list_items = parse_lists_paragraphs(body_html)
    for i, p in enumerate(paragraphs, start=1):
        insert_kv(cursor, email_id, subject, f"paragraph_{i}", p)
    for i, li in enumerate(list_items, start=1):
        insert_kv(cursor, email_id, subject, f"list_item_{i}", li)

    kv_lines = parse_key_value_lines(body_text)
    for key, value in kv_lines:
        insert_kv(cursor, email_id, subject, f"kvline:{key}", value)

    tables = parse_tables_from_html(body_html)
    for t in tables:
        t_index = t["index"]
        headers_list = t["headers"]
        rows = t["rows"]

        insert_kv(cursor, email_id, subject, f"table_{t_index}:json", json.dumps(t, ensure_ascii=False))

        if not headers_list:
            continue
        for r_index, row in enumerate(rows, start=1):
            for c_index, (header, value) in enumerate(zip(headers_list, row), start=1):
                header_key = header or f"col_{c_index}"
                insert_kv(cursor, email_id, subject, f"table_{t_index}:row_{r_index}:{header_key}", value)

    if has_attachments and token and mailbox:
        attachments = get_message_attachments(token, mailbox, email_id)
        for a_index, att in enumerate(attachments, start=1):
            base_key = f"attachment_{a_index}"
            insert_kv(cursor, email_id, subject, f"{base_key}:id", att.get("id", ""))
            insert_kv(cursor, email_id, subject, f"{base_key}:name", att.get("name", ""))
            insert_kv(cursor, email_id, subject, f"{base_key}:contentType", att.get("contentType", ""))
            insert_kv(cursor, email_id, subject, f"{base_key}:size", str(att.get("size", 0)))
            insert_kv(cursor, email_id, subject, f"{base_key}:isInline", str(att.get("isInline", False)))
            insert_kv(cursor, email_id, subject, f"{base_key}:contentId", att.get("contentId", "") or "")

            if STORE_ATTACHMENT_CONTENT:
                content_bytes = att.get("contentBytes")
                if content_bytes:
                    insert_kv(cursor, email_id, subject, f"{base_key}:contentBase64", content_bytes)


def main() -> None:
    required = {
        "AZURE_TENANT_ID": TENANT_ID,
        "AZURE_CLIENT_ID": CLIENT_ID,
        "AZURE_CLIENT_SECRET": CLIENT_SECRET,
        "AZURE_MAILBOX": MAILBOX,
        "DB_HOST": DB_HOST,
        "DB_USER": DB_USER,
        "DB_PASS": DB_PASS,
        "DB_NAME": DB_NAME,
    }
    missing = [k for k, v in required.items() if not v]
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    token = get_access_token()
    conn, cursor = open_db()
    try:
        messages = list_recent_messages(token, MAILBOX, top=50)
        if not messages:
            print("No messages found.")
            return

        target = select_latest_target_message(messages)
        if not target:
            print("No target message found.")
            return

        message_id = target["id"]
        subject_hint = target.get("subject", "")
        detail = get_message_detail(token, MAILBOX, message_id)

        store_email_every_detail(
            conn,
            cursor,
            detail,
            subject_hint=subject_hint,
            token=token,
            mailbox=MAILBOX,
        )

        conn.commit()
        print(f"Parsed and stored details for email_id={message_id} subject={subject_hint!r}")
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()

