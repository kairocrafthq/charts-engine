# Third-party notices

The User Engine's own code is under the Elastic License 2.0 (`LICENSE`). Its Docker images also contain the
third-party software below, each under its own licence. Every image carries this file and `LICENSE` in `/app`. Python packages keep their licence files in their `*.dist-info` folders inside the images;
the base images (python, node) carry their own notices.

## Programs downloaded into the engine image (`docker/engine.Dockerfile`)

| Component | Licence | Source |
|---|---|---|
| Tailscale (`tailscale`, `tailscaled`) | BSD 3-Clause, Copyright (c) 2020 Tailscale Inc & AUTHORS | https://github.com/tailscale/tailscale |
| cloudflared | Apache License 2.0, Copyright Cloudflare, Inc. | https://github.com/cloudflare/cloudflared |

The Apache License 2.0: https://www.apache.org/licenses/LICENSE-2.0. The BSD 3-Clause licence, as Tailscale ships it:

> Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
> following conditions are met:
> 1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
>    disclaimer.
> 2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the
>    following disclaimer in the documentation and/or other materials provided with the distribution.
> 3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote
>    products derived from this software without specific prior written permission.
>
> THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
> INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
> DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
> SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
> SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
> WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
> OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## Python packages (from the locks with their hashes)

Engine (`docker/engine-requirements.txt`, `docker/engine-nodeps-requirements.txt`): cryptography (Apache 2.0 or
BSD), ccxt (MIT), yfinance (Apache 2.0), websockets (BSD 3-Clause), requests (Apache 2.0), curl-cffi (MIT), pandas
(BSD 3-Clause), numpy (BSD 3-Clause), lxml (BSD 3-Clause), beautifulsoup4 (MIT), protobuf (BSD 3-Clause), peewee
(MIT), and their dependencies (certifi MPL 2.0, cffi MIT, charset-normalizer MIT, idna BSD 3-Clause, msgpack Apache
2.0, platformdirs MIT, pycparser BSD 3-Clause, python-dateutil Apache 2.0 or BSD, pytz MIT, soupsieve MIT,
typing-extensions PSF, tzdata Apache 2.0, urllib3 MIT, setuptools MIT).

Backtester (`backtester/requirements.txt`): numpy (BSD 3-Clause), numba and llvmlite (BSD 2-Clause), TA-Lib's Python
wrapper `ta-lib` (BSD 2-Clause) with the TA-Lib C library (BSD 3-Clause).

ML service (`backtester/requirements-ml.txt`, the ML image only, on top of the backtester's): PyTorch, CPU build
(`torch`, BSD 3-Clause; its bundled libraries' notices ship inside the wheel), filelock (Unlicense), fsspec
(BSD 3-Clause), Jinja2 and MarkupSafe (BSD 3-Clause), mpmath (BSD 3-Clause), NetworkX (BSD 3-Clause), SymPy
(BSD 3-Clause), typing_extensions (PSF 2.0).

## Runtimes

- Python (PSF License), in the `python` base images of the engine and the backtester.
- Node.js (MIT, with its bundled dependencies' licences in the image), the `node` base image of the jsworker.

## Fonts

- Archivo (SIL Open Font License 1.1), the setup page's font: `static/site/fonts/archivo.woff2`, its licence
  `static/site/fonts/OFL-Archivo.txt`.
