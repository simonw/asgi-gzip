#!/bin/bash
set -euo pipefail

read -r -a PYTHON_CMD <<< "${PYTHON:-python3}"
read -r -a SHOT_SCRAPER_CMD <<< "${SHOT_SCRAPER:-shot-scraper}"

# Build the wheel
"${PYTHON_CMD[@]}" -m build

# Find name of most recently built wheel, strip off the dist/
wheel=$(basename "$(ls -t dist/*.whl | head -n 1)")

# Create a blank index page
echo '
<script src="https://cdn.jsdelivr.net/pyodide/v314.0.0/full/pyodide.js"></script>
' > dist/index.html

# Run a server for that dist/ folder
"${PYTHON_CMD[@]}" -m http.server 8529 --directory dist &
server_pid=$!

# Register the kill_server function to be called on script exit
kill_server() {
  kill "$server_pid" 2>/dev/null || true
}
trap kill_server EXIT


"${SHOT_SCRAPER_CMD[@]}" javascript http://localhost:8529/ "
async () => {
  let pyodide = await loadPyodide();
  await pyodide.loadPackage('micropip');
  let output = await pyodide.runPythonAsync(\`
    import gzip
    import json
    import sys
    import micropip
    await micropip.install('http://localhost:8529/$wheel')
    from asgi_gzip import GZipMiddleware

    async def compressed_size(chunks):
        async def app(scope, receive, send):
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            for i, chunk in enumerate(chunks, 1):
                await send({
                    'type': 'http.response.body',
                    'body': chunk,
                    'more_body': i < len(chunks),
                })

        messages = []

        async def send(message):
            messages.append(message)

        scope = {'type': 'http', 'headers': [(b'accept-encoding', b'gzip')]}
        await GZipMiddleware(app)(scope, None, send)
        assert (b'content-encoding', b'gzip') in messages[0]['headers']
        body = b''.join(m['body'] for m in messages[1:])
        assert gzip.decompress(body) == b''.join(chunks)
        return len(body)

    assert sys.platform == 'emscripten'
    # Pyodide cannot start threads, so bodies over the 128 KiB
    # thread_minimum_size need to be compressed without one
    large = b'0123456789' * 100_000
    json.dumps({
        'small': await compressed_size([b'x' * 4000]),
        'large': await compressed_size([large]),
        'large_streaming': await compressed_size([large, large]),
    })
  \`);
  let sizes = JSON.parse(output);
  if (!(sizes.small > 0 && sizes.large > 0 && sizes.large_streaming > 0)) {
    throw 'Got ' + output + ', expected three compressed sizes';
  }
  return 'Test passed! ' + output;
}
"
