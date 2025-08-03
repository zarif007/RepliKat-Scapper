from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from playwright.async_api import async_playwright
from urllib.parse import urljoin, urlparse
import logging
from typing import Set, List
import asyncio
from collections import deque

app = FastAPI()
logging.basicConfig(level=logging.DEBUG)  # Increased to DEBUG for more insight
logger = logging.getLogger(__name__)

class URLRequest(BaseModel):
    url: str
    max_depth: int = 1  # Keep low for speed

async def fetch_page(url: str) -> str:
    logger.info(f"Fetching URL with Playwright: {url}")
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        try:
            # Reduced timeout, wait for DOM content
            await page.goto(url, timeout=10000, wait_until="domcontentloaded")
            # Scroll to trigger lazy-loaded content
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await page.wait_for_timeout(500)  # Minimal wait for JS
            html = await page.content()
            logger.info(f"Successfully fetched {url}")
            return html
        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
            return ""
        finally:
            await browser.close()

async def extract_routes(html: str, base_url: str) -> Set[str]:
    if not html:
        logger.warning(f"No HTML content for {base_url}")
        return set()
    
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    routes = set()
    max_links_per_page = 30  # Reduced link limit per page
    
    links = soup.find_all('a', href=True)[:max_links_per_page]
    logger.info(f"Found {len(links)} <a> tags in {base_url}")
    
    for link in links:
        href = link['href']
        logger.debug(f"Processing link href: {href}")
        absolute_url = urljoin(base_url, href)
        parsed_url = urlparse(absolute_url)
        
        if parsed_url.netloc == urlparse(base_url).netloc:
            route = parsed_url.scheme + "://" + parsed_url.netloc + parsed_url.path
            route = route.rstrip('/')
            if route and not parsed_url.fragment:
                routes.add(route)
                logger.debug(f"Found route: {route}")
        else:
            logger.debug(f"Skipped external URL: {absolute_url}")
            
    logger.info(f"Extracted {len(routes)} unique routes from {base_url}")
    return routes

async def crawl_routes(start_url: str, max_depth: int) -> List[str]:
    visited = set()
    routes = set()
    queue = deque([(start_url, 0)])  # (url, depth)
    max_routes = 15  # Limit to 15 routes
    
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        while queue and len(visited) < max_routes:
            async with asyncio.Semaphore(2):  # Limit to 2 concurrent requests
                url, depth = queue.popleft()  # BFS
                if depth > max_depth or url in visited:
                    logger.debug(f"Skipping {url} (depth: {depth}, visited: {url in visited})")
                    continue
                
                visited.add(url)
                logger.info(f"Crawling {url} at depth {depth} (visited {len(visited)}/{max_routes})")
                
                page = await browser.new_page()
                try:
                    await page.goto(url, timeout=10000, wait_until="domcontentloaded")
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(500)
                    html = await page.content()
                    logger.info(f"Successfully fetched {url}")
                except Exception as e:
                    logger.error(f"Error fetching {url}: {e}")
                    html = ""
                finally:
                    await page.close()
                
                if not html:
                    logger.warning(f"No content returned for {url}")
                    continue
                
                new_routes = await extract_routes(html, url)
                routes.update(new_routes)
                
                for route in new_routes:
                    if route not in visited and len(visited) < max_routes:
                        queue.append((route, depth + 1))
                        logger.debug(f"Queued route: {route} at depth {depth + 1}")
                
                logger.info(f"Queue size: {len(queue)}")
        
        await browser.close()
    
    logger.info(f"Total routes found: {len(routes)}")
    return sorted(list(routes))

@app.post("/crawl")
async def crawl_website(request: URLRequest):
    logger.info(f"Received request to crawl {request.url} with max_depth {request.max_depth}")
    try:
        routes = await crawl_routes(request.url, request.max_depth)
        logger.info(f"Returning {len(routes)} routes")
        return {"routes": routes}
    except Exception as e:
        logger.error(f"Error crawling {request.url}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)