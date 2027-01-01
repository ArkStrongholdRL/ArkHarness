"""Pick the fastest download source. Runs on the first start, before any third-party package is there.

Every file is checked against a digest shipped with the program, so a mirror is never trusted with its content.
"""

import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from http.client import HTTPException
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

AGENT = {"User-Agent": "ArkHarness"}
CNB = "https://cnb.cool/harcochen/ArkHarness/-/releases"
RELEASES = (CNB, "https://github.com/ArkStrongholdRL/ArkHarness/releases")
INDEXES = ("https://pypi.org/simple", "https://pypi.tuna.tsinghua.edu.cn/simple", "https://mirrors.cloud.tencent.com/pypi/simple",
           "https://mirrors.ustc.edu.cn/pypi/simple", "https://repo.huaweicloud.com/repository/pypi/simple",
           "https://mirrors.aliyun.com/pypi/simple")
CORE = ("https://github.com/ArkStrongholdRL/ArkGuardRL-Core/releases", "https://cnb.cool/harcochen/ArkGuardRL-Core/-/releases")
FAILURES = (OSError, HTTPException, ValueError)
SAMPLE = 1024 * 1024
SECONDS = 3  # How long one source is measured.
PATIENCE = 8  # When to stop waiting for the ones that have not answered.


def release_urls(tag, name):
    return [f"{source}/download/{tag}/{name}" for source in RELEASES]


def core_urls(url):
    """The Core wheel at the address uv.lock pins and at its mirror."""
    return list(dict.fromkeys((url.replace(*CORE), url)))


def speed(url):
    """Bytes per second over the start of the file, without the time to connect."""
    with urlopen(Request(url, headers={**AGENT, "Range": f"bytes=0-{SAMPLE - 1}"}), timeout=SECONDS) as response:
        start, size = time.monotonic(), 0
        while size < SAMPLE and time.monotonic() - start < SECONDS and (chunk := response.read1(64 * 1024)):
            size += len(chunk)
    return size / max(time.monotonic() - start, 0.001)


def index_speed(index, project, digest):
    """A mirror can answer its page quickly and still serve files slowly, so measure the pinned file itself."""
    with urlopen(Request(f"{index}/{project}/", headers=AGENT), timeout=SECONDS) as response:
        page, base = response.read().decode("utf-8", "replace"), response.geturl()
    link = re.search(rf'href="([^"]+#sha256={digest})"', page)
    if not link:
        raise ValueError(f"{index} 没有 {project} 的所需版本")
    return speed(urljoin(base, link[1]))


def rank(sources, measure=speed):
    """The sources, fastest first. Those that failed or never answered stay at the end as a last resort."""
    from tools.bootstrap import log

    if len(sources) < 2:
        return list(sources)
    pool = ThreadPoolExecutor(len(sources))
    jobs = {source: pool.submit(measure, source) for source in sources}
    wait(jobs.values(), timeout=PATIENCE)
    pool.shutdown(wait=False, cancel_futures=True)
    rates = {source: job.result() if job.done() and not job.cancelled() and not job.exception() else 0
             for source, job in jobs.items()}
    log("sources " + ", ".join(f"{urlsplit(source).hostname} {rate / 1024:.0f} KB/s" for source, rate in rates.items()))
    return sorted(sources, key=lambda source: -rates[source])


def download(urls, target, *, sha256=None, size=None, report=None):
    """Save the file from the fastest source, moving on to the next when one fails or delivers something else."""
    error = None
    for url in rank(urls):
        try:
            digest, done = hashlib.sha256(), 0
            with urlopen(Request(url, headers=AGENT), timeout=20) as response, target.open("wb") as out:
                while chunk := response.read(512 * 1024):
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if size and done > size:
                        raise ValueError("下载大小超出清单")
                    if report and size:
                        report(done * 100 // size)
            if size and done != size or sha256 and digest.hexdigest() != sha256:
                raise ValueError("下载校验失败")
            return
        except FAILURES as problem:
            error = problem
    raise RuntimeError(f"下载失败，请检查网络后重试。{error}")
