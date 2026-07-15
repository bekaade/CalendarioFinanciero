from flask import Flask, jsonify
from curl_cffi import requests as cf_requests
from datetime import datetime
import threading

app = Flask(__name__)

# Sesión persistente (mantiene cookies) + crumb cacheado, protegidos por un lock
# porque Flask en debug puede atender requests en threads distintos.
_session = cf_requests.Session(impersonate='chrome')
_crumb = None
_lock = threading.Lock()


@app.after_request
def add_cors_headers(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type'
    return response


def get_crumb(force_refresh=False):
    """Consigue cookies + crumb de Yahoo. Los cachea; si force_refresh, los renueva."""
    global _crumb
    with _lock:
        if _crumb and not force_refresh:
            return _crumb

        # Pisa cookies iniciales (necesario antes de pedir el crumb)
        _session.get('https://fc.yahoo.com', timeout=10)
        resp = _session.get('https://query1.finance.yahoo.com/v1/test/getcrumb', timeout=10)
        crumb = resp.text.strip()

        if not crumb or 'Too Many Requests' in crumb or len(crumb) > 50:
            raise RuntimeError(f'no se pudo obtener crumb de Yahoo (respuesta: {crumb[:100]!r})')

        _crumb = crumb
        return _crumb


def fetch_quote_summary(ticker, modules='calendarEvents'):
    """Llama a quoteSummary con crumb. Si Yahoo rechaza el crumb (401), lo renueva y reintenta una vez."""
    crumb = get_crumb()
    resp = _session.get(
        f'https://query1.finance.yahoo.com/v10/finance/quoteSummary/{ticker}',
        params={'modules': modules, 'crumb': crumb},
        timeout=10
    )

    if resp.status_code == 401:
        crumb = get_crumb(force_refresh=True)
        resp = _session.get(
            f'https://query1.finance.yahoo.com/v10/finance/quoteSummary/{ticker}',
            params={'modules': modules, 'crumb': crumb},
            timeout=10
        )

    return resp


def extract_timestamp(node):
    """Yahoo a veces devuelve {'raw': 169..., 'fmt': '...'} y a veces una lista de esos dicts."""
    if not node:
        return None
    if isinstance(node, list):
        node = node[0] if node else None
    if not node:
        return None
    raw = node.get('raw') if isinstance(node, dict) else None
    if raw is None:
        return None
    return datetime.fromtimestamp(raw).strftime('%Y-%m-%d')


@app.route('/api/calendar/<ticker>')
def calendar(ticker):
    ticker = ticker.upper().strip()
    try:
        resp = fetch_quote_summary(ticker)

        if resp.status_code != 200:
            return jsonify({
                'ticker': ticker,
                'next_earnings_date': None,
                'next_dividend_date': None,
                'error': f'Yahoo respondió {resp.status_code}: {resp.text[:150]}'
            }), 502

        data = resp.json()
        result = data.get('quoteSummary', {}).get('result')

        if not result:
            return jsonify({
                'ticker': ticker,
                'next_earnings_date': None,
                'next_dividend_date': None,
                'note': 'ticker no encontrado o sin datos de calendario'
            })

        events = result[0].get('calendarEvents', {}) or {}

        earnings_node = events.get('earnings', {}).get('earningsDate')
        earnings_date = extract_timestamp(earnings_node)

        dividend_node = events.get('dividendDate')
        dividend_date = extract_timestamp(dividend_node)

        today = datetime.now().date()

        if dividend_date:
            dividend_dt = datetime.strptime(dividend_date, "%Y-%m-%d").date()
            if dividend_dt < today:
                dividend_date = None

        return jsonify({
            'ticker': ticker,
            'next_earnings_date': earnings_date,
            'next_dividend_date': dividend_date
        })

    except Exception as e:
        return jsonify({
            'ticker': ticker,
            'next_earnings_date': None,
            'next_dividend_date': None,
            'error': str(e)
        }), 500


@app.route('/debug/<ticker>')
def debug(ticker):
    """Devuelve la respuesta cruda de Yahoo tal cual, para ver qué estructura viene."""
    ticker = ticker.upper().strip()
    resp = fetch_quote_summary(ticker)
    
    return jsonify({
        'status_code': resp.status_code,
        'raw_body': resp.json() if resp.headers.get('content-type', '').startswith('application/json') else resp.text
    })


@app.route('/')
def health():
    return jsonify({'status': 'ok', 'msg': 'backend de calendario financiero corriendo'})


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=True)
