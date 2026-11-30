"""Exercise hundreds of synthetic concurrent HTTP calls without platform access."""
import asyncio
import base64
import json
import socket
import threading
import time
from uuid import UUID

import httpx
import uvicorn

from signing_service.api import create_app
from signing_service.auth import DeviceAuthorizer


def test_five_hundred_simultaneous_http_signatures():
    devices = [str(UUID(int=UUID('11111111-1111-4111-8111-111111111100').int + n)) for n in range(10)]
    tokens = ['synthetic_device_' + str(n) + '_' + 'x' * 40 for n in range(10)]
    identities = dict(zip(tokens, devices, strict=True))

    def identity(request):
        token = request.headers['authorization'].removeprefix('Bearer ')
        return httpx.Response(200, headers={'Cache-Control': 'no-store'},
                              json={'device_id': identities[token], 'device_enabled': True})

    authorizer = DeviceAuthorizer('http://127.0.0.1', transport=httpx.MockTransport(identity))
    app = create_app(authorizer)
    running, peak = 0, 0

    @app.middleware('http')
    async def track_requests(request, call_next):
        nonlocal running, peak
        if request.url.path != '/v1/sign':
            return await call_next(request)
        running += 1
        peak = max(peak, running)
        try:
            return await call_next(request)
        finally:
            running -= 1

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', 0))
    listener.listen(1024)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error',
                                           access_log=False, lifespan='on'))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, 'isolated test server did not start'

        async def exercise():
            limits = httpx.Limits(max_connections=550, max_keepalive_connections=100)
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', limits=limits,
                                         timeout=120, trust_env=False) as client:
                gate = asyncio.Event()

                async def one(number):
                    index = number % len(devices)
                    body = b'' if number % 2 else json.dumps({'title': '模拟商品', 'n': number},
                                                            ensure_ascii=False).encode('utf-8')
                    payload = {'query': f'appid=1&item={number}', 'user_agent': 'synthetic agent',
                               'body_base64': base64.b64encode(body).decode('ascii'),
                               'aid': 4272 if body else 6383, 'page_id': 6241}
                    headers = {'Authorization': 'Bearer ' + tokens[index], 'X-Device-ID': devices[index]}
                    await gate.wait()
                    started = time.monotonic()
                    response = await client.post('/v1/sign', headers=headers, json=payload)
                    return response, time.monotonic() - started

                jobs = [asyncio.create_task(one(number)) for number in range(500)]
                gate.set()
                return await asyncio.gather(*jobs)

        started = time.monotonic()
        responses = asyncio.run(exercise())
        elapsed = time.monotonic() - started
        latencies = sorted(latency for _, latency in responses)
        assert len(responses) == 500
        assert all(response.status_code == 200 and isinstance(response.json().get('signature'), str)
                   and len(response.json()['signature']) > 50 for response, _ in responses)
        assert peak >= 100, f'only {peak} simultaneous requests reached the server'
        print(f'500 HTTP requests: success=500 peak={peak} total={elapsed:.2f}s '
              f'p50={latencies[249]:.2f}s p95={latencies[474]:.2f}s p99={latencies[494]:.2f}s')
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        listener.close()
        assert not thread.is_alive(), 'isolated test server did not stop'
