from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from playwright.async_api import async_playwright, Error as PlaywrightError
from urllib.parse import urlparse, urljoin, urlunparse
import asyncio

app = FastAPI()

class UrlRequest(BaseModel):
    url: str
    max_depth: int = 5
    max_links: int = 20
    wait_for_js: bool = True  

class ResourceRequest(BaseModel):
    url: str

class Link(BaseModel):
    href: str
    text: str
    depth: int

class Resource(BaseModel):
    url: str
    type: str
    content: str

async def is_valid_url(url: str) -> bool:
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except:
        return False

def remove_query_params(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, '', parsed.fragment))

def is_asset_url(url: str) -> bool:
    """Fast Python-based asset URL filtering"""
    url_lower = url.lower()
    
    # File extensions to filter out
    asset_extensions = (
        '.css', '.js', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', 
        '.ico', '.woff', '.woff2', '.ttf', '.eot', '.mp4', '.mp3', '.wav',
        '.pdf', '.zip', '.rar', '.tar', '.gz', '.xml', '.json', '.txt'
    )
    
    # Path patterns to filter out
    asset_patterns = (
        '/_next/static/', '/static/', '/assets/', '/css/', '/js/', 
        '/images/', '/img/', '/fonts/', '/media/', '/favicon',
        '.min.css', '.min.js', '/build/', '/dist/'
    )
    
    # Check file extensions
    if url_lower.endswith(asset_extensions):
        return True
    
    # Check path patterns
    if any(pattern in url_lower for pattern in asset_patterns):
        return True
    
    return False

async def wait_for_spa_content(page, timeout=10000):
    try:
        await asyncio.wait_for(asyncio.gather(
            page.wait_for_load_state("networkidle", timeout=timeout),
            page.wait_for_function("""
                () => {
                    if (window.React && window.React.version) return true;
                    if (window.Vue) return true;
                    if (window.ng && window.ng.version) return true;
                    const links = document.querySelectorAll('a[href]');
                    return links.length > 5;
                }
            """, timeout=timeout),
            return_when=asyncio.FIRST_COMPLETED
        ), timeout=timeout/1000)
    except:
        pass

@app.post("/get_routes", response_model=list[Link])
async def get_routes_from_page(request: UrlRequest):
    try:
        if not await is_valid_url(request.url):
            raise HTTPException(status_code=400, detail="Invalid or missing URL")

        url_obj = urlparse(request.url)
        base_domain = url_obj.netloc

        queue = [(request.url, 0)]  # (href, depth)
        visited = set()
        all_links = []
        all_links_set = set()

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    '--no-sandbox',
                    '--disable-setuid-sandbox',
                    '--disable-dev-shm-usage',
                    '--disable-background-timer-throttling',
                    '--disable-backgrounding-occluded-windows',
                    '--disable-renderer-backgrounding',
                    '--disable-features=TranslateUI',
                    '--disable-ipc-flooding-protection',
                    '--disable-web-security',
                ]
            )
            
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 720},
                bypass_csp=True,
                java_script_enabled=request.wait_for_js
            )
            
            # Only block images and media to keep CSS/JS for proper rendering
            await context.route("**/*", lambda route: (
                route.abort() if route.request.resource_type in ["image", "font", "media"] 
                else route.continue_()
            ))
            
            page = await context.new_page()
            page.set_default_timeout(30000)
            
            while queue and len(all_links) < request.max_links:
                current_href, depth = queue.pop(0)
                clean_href = remove_query_params(current_href)
                
                if clean_href in visited or depth > request.max_depth:
                    continue
                
                visited.add(clean_href)
                
                try:
                    page_links, next_queue_items = await process_page(page, current_href, depth, base_domain, request.wait_for_js)
                    
                    for link_data in page_links:
                        if len(all_links) >= request.max_links:
                            break
                            
                        clean_href = link_data["href"]
                        if clean_href not in all_links_set:
                            all_links_set.add(clean_href)
                            all_links.append(Link(
                                href=clean_href,
                                text=link_data["text"],
                                depth=link_data["depth"]
                            ))
                    
                    queue.extend((item["href"], item["depth"]) for item in next_queue_items 
                               if remove_query_params(item["href"]) not in visited 
                               and item["depth"] <= request.max_depth)
                    
                    # Sort queue by depth to prioritize shallower links
                    queue.sort(key=lambda x: x[1])
                    
                except Exception as e:
                    print(f"Error processing {current_href}: {str(e)}")
                    continue

            await browser.close()

        return all_links

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch routes: {str(e)}")

@app.post("/get_resources", response_model=list[Resource])
async def get_resources_from_page(request: ResourceRequest):
    try:
        if not await is_valid_url(request.url):
            raise HTTPException(status_code=400, detail="Invalid or missing URL")

        resources = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    '--no-sandbox',
                    '--disable-setuid-sandbox',
                    '--disable-dev-shm-usage',
                    '--disable-background-timer-throttling',
                    '--disable-backgrounding-occluded-windows',
                    '--disable-renderer-backgrounding',
                    '--disable-features=TranslateUI',
                    '--disable-ipc-flooding-protection',
                    '--disable-web-security',
                ]
            )
            
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 720},
                bypass_csp=True,
                java_script_enabled=True
            )
            
            page = await context.new_page()
            page.set_default_timeout(30000)
            
            async def handle_response(response):
                if response.request.resource_type in ["stylesheet", "script"]:
                    try:
                        content = await response.text()
                        resources.append(Resource(
                            url=response.url,
                            type=response.request.resource_type,
                            content=content
                        ))
                    except:
                        pass
            
            page.on("response", handle_response)
            
            await page.goto(request.url, wait_until="domcontentloaded", timeout=15000)
            await wait_for_spa_content(page, timeout=8000)
            
            await browser.close()

        return resources

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch resources: {str(e)}")

async def process_page(page, href, depth, base_domain, wait_for_js):
    try:
        if wait_for_js:
            await page.goto(href, wait_until="domcontentloaded", timeout=15000)
            await wait_for_spa_content(page, timeout=8000)
            # Give extra time for dynamic content to load
            await asyncio.sleep(2)
        else:
            await page.goto(href, wait_until="domcontentloaded", timeout=10000)

        # Fast link extraction - minimal JS processing
        links = await page.evaluate("""
            () => {
                const anchors = Array.from(document.querySelectorAll('a[href], area[href]'));
                const linkMap = new Map();
                
                anchors.forEach(anchor => {
                    let href = anchor.href || anchor.getAttribute('href');
                    if (!href || href.startsWith('#') || href.startsWith('mailto:') || 
                        href.startsWith('tel:') || href.startsWith('javascript:')) {
                        return;
                    }
                    
                    // Convert relative URLs to absolute
                    try {
                        href = new URL(href, window.location.href).href;
                    } catch (e) {
                        return;
                    }
                    
                    const text = (anchor.textContent || anchor.innerText || '').trim();
                    
                    if (!linkMap.has(href)) {
                        linkMap.set(href, text);
                    }
                });
                
                return Array.from(linkMap.entries()).map(([href, text]) => ({
                    href,
                    text: text || 'Link'
                }));
            }
        """)

        page_links = []
        next_queue_items = []
        
        for link in links:
            if not link["href"]:
                continue
                
            absolute_href = urljoin(href, link["href"])
            clean_href = remove_query_params(absolute_href)
            
            parsed_href = urlparse(clean_href)
            if parsed_href.netloc != base_domain:
                continue
            
            # Filter out asset URLs in Python (faster)
            if is_asset_url(clean_href):
                continue
                
            page_links.append({
                "href": clean_href,
                "text": link["text"],
                "depth": depth + 1
            })
            
            if depth + 1 <= 5:
                next_queue_items.append({"href": clean_href, "depth": depth + 1})
        
        return page_links, next_queue_items
        
    except Exception as e:
        print(f"Error processing {href}: {str(e)}")
        return [], []