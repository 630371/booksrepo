# app.py
import os
import logging
from datetime import datetime

from flask import Flask, jsonify, render_template
from flask_cors import CORS
import requests

try:
    import mysql.connector
except Exception:  # pragma: no cover
    mysql = None  # type: ignore

# Attempt to import DB config; allow app to run without DB
try:
    from config import DB_CONFIG  # type: ignore
except Exception:
    DB_CONFIG = None  # type: ignore


# -----------------------------------------------------------------------------
# App setup
# -----------------------------------------------------------------------------
app = Flask(__name__)
CORS(app)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# External API configuration
# -----------------------------------------------------------------------------
EXTERNAL_REPORTS_URL = os.getenv(
    "EXTERNAL_REPORTS_URL",
    "http://13.203.154.47:8080/servelet1_war/getReports?format=json",
)
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "10"))


# -----------------------------------------------------------------------------
# Database helpers
# -----------------------------------------------------------------------------
def get_db_connection():
    """Create and return a database connection, or raise if not configured."""
    if DB_CONFIG is None:
        raise RuntimeError("Database configuration not found. Set DB_CONFIG in config.py")
    if mysql is None:
        raise RuntimeError("mysql-connector not available in the environment")
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        return connection
    except Exception as exc:  # pragma: no cover
        logger.error(f"Database connection failed: {exc}")
        raise


# -----------------------------------------------------------------------------
# Page routes
# -----------------------------------------------------------------------------
@app.route('/')
def index():
    """Serve the main dashboard page."""
    return render_template('index.html')


@app.route('/exchange-dashboard')
def exchange_dashboard():
    """Serve the exchange dashboard page."""
    return render_template('exchange_dashboard.html')


# -----------------------------------------------------------------------------
# API routes - External proxy and DB-backed
# -----------------------------------------------------------------------------
@app.route('/api/reports')
def proxy_reports():
    """Proxy to the external reports API (authoritative source)."""
    try:
        response = requests.get(EXTERNAL_REPORTS_URL, timeout=HTTP_TIMEOUT_SECONDS)
        response.raise_for_status()
        return jsonify(response.json())
    except requests.exceptions.RequestException as exc:
        logger.error(f"Error fetching data from external API: {exc}")
        return jsonify({'success': False, 'error': 'Failed to fetch data from external API'}), 502


@app.route('/api/reports/db')
def get_all_reports_db():
    """Get all report data from the database (if configured)."""
    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        query = (
            """
            SELECT id, email_id, subject, report_key, report_value, created_at
            FROM email_reports
            ORDER BY created_at DESC, email_id, report_key
            """
        )
        cursor.execute(query)
        reports = cursor.fetchall()
        return jsonify({
            'success': True,
            'count': len(reports),
            'data': reports,
            'source': 'database',
            'timestamp': datetime.now().isoformat()
        })
    except Exception as exc:
        logger.error(f"Database error in /api/reports/db: {exc}")
        return jsonify({
            'success': False,
            'error': 'Failed to fetch data from database',
            'message': str(exc),
            'timestamp': datetime.now().isoformat()
        }), 500
    finally:
        if cursor:
            cursor.close()
        if connection:
            try:
                connection.close()
            except Exception:
                pass


@app.route('/api/reports/latest')
def get_latest_report():
    """Get data from the latest report only (database)."""
    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            (
                """
                SELECT email_id, subject, MAX(created_at) as latest_date
                FROM email_reports
                GROUP BY email_id, subject
                ORDER BY latest_date DESC
                LIMIT 1
                """
            )
        )
        latest_report = cursor.fetchone()
        if not latest_report:
            return jsonify({
                'success': True,
                'data': [],
                'message': 'No reports found',
                'timestamp': datetime.now().isoformat()
            })

        cursor.execute(
            (
                """
                SELECT report_key, report_value
                FROM email_reports
                WHERE email_id = %s
                ORDER BY report_key
                """
            ),
            (latest_report['email_id'],),
        )
        rows = cursor.fetchall()
        return jsonify({
            'success': True,
            'email_id': latest_report['email_id'],
            'subject': latest_report['subject'],
            'timestamp': latest_report['latest_date'],
            'data': rows,
            'count': len(rows)
        })
    except Exception as exc:
        logger.error(f"Database error in /api/reports/latest: {exc}")
        return jsonify({
            'success': False,
            'error': 'Failed to fetch latest report',
            'message': str(exc),
            'timestamp': datetime.now().isoformat()
        }), 500
    finally:
        if cursor:
            cursor.close()
        if connection:
            try:
                connection.close()
            except Exception:
                pass


@app.route('/api/servers/status')
def get_server_status():
    """Get server health status (database)."""
    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        query = (
            """
            SELECT
                MAX(CASE WHEN report_key = 'Server' THEN report_value END) as server_name,
                MAX(CASE WHEN report_key = 'Status' THEN report_value END) as status,
                MAX(CASE WHEN report_key = 'Ping' THEN report_value END) as ping,
                MAX(CASE WHEN report_key = 'Uptime (hrs)' THEN report_value END) as uptime,
                MAX(CASE WHEN report_key = 'Site' THEN report_value END) as site,
                MAX(CASE WHEN report_key = 'Roles' THEN report_value END) as roles
            FROM email_reports
            WHERE report_key IN ('Server', 'Status', 'Ping', 'Uptime (hrs)', 'Site', 'Roles')
            GROUP BY email_id
            HAVING server_name IS NOT NULL AND server_name != 'Server'
            ORDER BY server_name
            """
        )
        cursor.execute(query)
        servers = cursor.fetchall()
        return jsonify({
            'success': True,
            'servers': servers,
            'count': len(servers),
            'timestamp': datetime.now().isoformat()
        })
    except Exception as exc:
        logger.error(f"Database error in /api/servers/status: {exc}")
        return jsonify({
            'success': False,
            'error': 'Failed to fetch server status',
            'message': str(exc),
            'timestamp': datetime.now().isoformat()
        }), 500
    finally:
        if cursor:
            cursor.close()
        if connection:
            try:
                connection.close()
            except Exception:
                pass


@app.route('/api/health')
def health_check():
    """Simple health check endpoint for external API and optional DB."""
    # External API check
    external_ok = False
    external_error = None
    try:
        r = requests.get(EXTERNAL_REPORTS_URL, timeout=HTTP_TIMEOUT_SECONDS)
        r.raise_for_status()
        external_ok = True
    except Exception as exc:  # pragma: no cover
        external_error = str(exc)

    # Database check (optional)
    db_status = 'not_configured' if DB_CONFIG is None else 'disconnected'
    data_count = None
    try:
        if DB_CONFIG is not None:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM email_reports")
            data_count = cur.fetchone()[0]
            db_status = 'connected'
            cur.close()
            conn.close()
    except Exception as exc:  # pragma: no cover
        db_status = f"error: {exc}"

    return jsonify({
        'status': 'healthy' if external_ok else 'degraded',
        'service': 'exchange-health-api',
        'external_api': 'reachable' if external_ok else 'unreachable',
        'external_error': external_error,
        'database': db_status,
        'record_count': data_count,
        'timestamp': datetime.now().isoformat()
    }), (200 if external_ok else 206)


@app.route('/api')
def api_info():
    """API information endpoint."""
    return jsonify({
        'api_name': 'Exchange Health Check API',
        'version': '1.1',
        'endpoints': {
            '/api/reports': 'Get report data (external API proxy)',
            '/api/reports/db': 'Get all report data from database',
            '/api/reports/latest': 'Get latest report from database',
            '/api/servers/status': 'Get server health status from database',
            '/api/health': 'Health check endpoint'
        },
        'timestamp': datetime.now().isoformat()
    })


# -----------------------------------------------------------------------------
# Error handlers
# -----------------------------------------------------------------------------
@app.errorhandler(404)
def not_found(error):  # noqa: ARG001
    return jsonify({
        'success': False,
        'error': 'Endpoint not found',
        'message': 'The requested URL was not found on the server',
        'timestamp': datetime.now().isoformat()
    }), 404


@app.errorhandler(500)
def internal_error(error):  # noqa: ARG001
    return jsonify({
        'success': False,
        'error': 'Internal server error',
        'message': 'An internal server error occurred',
        'timestamp': datetime.now().isoformat()
    }), 500


# -----------------------------------------------------------------------------
# Dev server
# -----------------------------------------------------------------------------
if __name__ == '__main__':
    print("\U0001F680 Starting Exchange Health Check Web Server...")
    print("\U0001F4CA Available routes:")
    print("   - http://localhost:5000/ (Home Page)")
    print("   - http://localhost:5000/exchange-dashboard (Exchange Dashboard)")
    print("   - http://localhost:5000/api (API Info)")
    print("   - http://localhost:5000/api/reports (External reports proxy)")
    print("   - http://localhost:5000/api/reports/db (All data from DB)")
    print("   - http://localhost:5000/api/reports/latest (Latest report from DB)")
    print("   - http://localhost:5000/api/servers/status (Server status from DB)")
    print("   - http://localhost:5000/api/health (Health check)")
    print("\n\u26A1 Server is running...")

    app.run(debug=True, host='0.0.0.0', port=5000)

