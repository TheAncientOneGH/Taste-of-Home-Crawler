#!/usr/bin/env python3
"""
Taste of Home Recipe Crawler
A Selenium-based web crawler to collect recipe data from tasteofhome.com
Collects: recipe name, ingredients, instructions, category, and an image
Version: 1.0 - Initial Release
Author: Doug - TheAncientOne (TheAncientOneGH)
"""

appname = "Taste of Home Crawler"
verstr = "1.0"
domhref = "https://"
domain = "www.tasteofhome.com"
dbase = "toh.db"
# uagent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
uagent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

def inPack(pack):
    try:
        # If it does exist, try to update.
        subprocess.check_call([sys.executable, "-m", "pip", "install", pack, "--upgrade", "--no-warn-script-location"])
        __import__(pack)
    except ImportError:
        # Fallback is to just install it.
        subprocess.check_call([sys.executable, "-m", "pip", "install", pack, "--no-warn-script-location"])
    return

import os
import sys
import subprocess
import threading
import queue
import re
import time
import json
import signal
import argparse
import html
import sqlite3
from datetime import datetime
from urllib.parse import urljoin, urlparse
from pathlib import Path
inPack("selenium")
inPack("urllib3")
inPack("Pillow")
inPack("webdriver-manager")
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException

# Error logging function
def log_error(message):
    """Write error message to tohc_errors.log"""
    try:
        log_file = Path("output") / "tohc_errors.log"
        log_file.parent.mkdir(exist_ok=True)
        timestamp = datetime.now().isoformat()
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{timestamp}] {message}\n")
    except Exception:
        # If we can't write to log file, at least try to print
        print(f"Failed to write to error log: {message}")

inPack("requests")
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Configuration
BASE_URL = "https://www.tasteofhome.com"
DATA_DIR = Path("output")
IMAGES_DIR = DATA_DIR / "images"
THUMBS_DIR = DATA_DIR / "thumbs"
RESUME_DIR = DATA_DIR / "resume"
COLLECTED_DIR = DATA_DIR / "resume/"
RESUME_FILE = RESUME_DIR / "resume.json"
COLLECTED_FILE = COLLECTED_DIR / "collected_recipes.json"
SKIP_DIR = Path("skip")
SKIP_FILE = SKIP_DIR / "skiplist.json"
IGNORE_FILE = SKIP_DIR / "ignore.json"
DB_DIR = DATA_DIR / "db"
DB_FILE = DB_DIR / "toh.db"

# Ensure directories exist
DATA_DIR.mkdir(exist_ok=True)
IMAGES_DIR.mkdir(exist_ok=True)
THUMBS_DIR.mkdir(exist_ok=True)
RESUME_DIR.mkdir(exist_ok=True)
COLLECTED_DIR.mkdir(exist_ok=True)
SKIP_DIR.mkdir(exist_ok=True)
DB_DIR.mkdir(exist_ok=True)

class RecipeCrawler:
    def __init__(self, full_run=False):
        self.driver = None
        self.visited_urls = set()
        self.collected_recipes = {}
        self.full_run = full_run
        self.running = True
        self.progress = {"last_url": None, "total_collected": 0, "last_update": None}
        self.input_queue = queue.Queue()
        self.input_thread = None
        self.crawl_queue = []
        self.skipped_urls = set()
        self.ignore_patterns = []
        self.db_conn = None
        # Load saved state
        self.load_ignorelist()
        self.load_progress()
        self.load_collected()
        self.load_skiplist()
        # Initialize database
        self.init_database()
        # Setup signal handlers
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

    def signal_handler(self, signum, frame):
        """Handle Ctrl+C gracefully"""
        print("\nShutdown signal received. Saving progress...")
        self.save_progress()
        self.running = False
        sys.exit(0)

    def _input_thread_func(self):
        """Thread function to read user input"""
        try:
            while self.running:
                try:
                    user_input = sys.stdin.readline()
                    if not user_input:  # EOF
                        break
                    user_input = user_input.strip().lower()
                    self.input_queue.put(user_input)
                except (OSError, EOFError):
                    break
        except Exception:
            pass

    def check_user_input(self):
        """Check if user has requested shutdown or added URLs to queue (non-blocking)"""
        should_shutdown = False
        try:
            while True:
                user_input = self.input_queue.get_nowait()
                if user_input == "x":
                    should_shutdown = True
                elif user_input.startswith("get:"):
                    # Extract URL after "get:"
                    url = user_input[4:].strip()
                    if url:
                        # Validate URL format (basic)
                        parsed = urlparse(url)
                        if not parsed.scheme:
                            url = "https://" + url
                        # Only add if it's a tasteofhome.com URL
                        if "tasteofhome.com" in urlparse(url).netloc:
                            if (
                                url not in self.crawl_queue
                                and url not in self.visited_urls
                                and url not in self.skipped_urls
                                and not self.should_ignore(url)
                            ):
                                # self.crawl_queue.append(url)
                                self.crawl_queue.insert(0, url)
                                print(f"\nQueue Size: {len(self.crawl_queue)}")
                                print(f"\nAdded to queue: {url}")
                            elif self.should_ignore(url):
                                print(f"\nIgnored (matches ignore pattern): {url}")
                        else:
                            print(f"\nOnly tasteofhome.com URLs are supported: {url}")
                # Ignore other inputs
        except queue.Empty:
            pass
        return should_shutdown

    def setup_driver(self):
        """Initialize Selenium WebDriver"""
        options = webdriver.ChromeOptions()
        options.add_argument("--headless")  # Run in background / Not recommended
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        self.driver = webdriver.Chrome(options=options)
        self.driver.execute_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        self.driver.implicitly_wait(10)

    def load_progress(self):
        """Load progress from file to resume"""
        if not self.full_run and RESUME_FILE.exists():
            try:
                with open(RESUME_FILE, "r") as f:
                    self.progress = json.load(f)
                print(f"Resuming from: {self.progress.get('last_url', 'start')}")
            except Exception as e:
                log_error(f"Error loading progress: {e}")
                print(f"Error loading progress: {e}")

    def stripClean(self, text: str) -> str:
        if not text:
            return ""

        cleaned = re.sub(
            r"\s*\(Video Recipe\)\s*|\s*VIDEO\s*", " ", text, flags=re.IGNORECASE
        )
        cleaned = cleaned.replace(" ", "_")
        cleaned = re.sub(r"_+", "_", cleaned)
        cleaned = cleaned.replace("%", "--PCENT--")
        cleaned = cleaned.replace("&", "--AND--")
        cleaned = re.sub(r'[()“”’!\',"<>:/\\|?*\[\]]', "", cleaned)
        cleaned = cleaned.strip("_ \n")
        return cleaned

    def load_collected(self):
        """Load already collected recipes"""
        if COLLECTED_FILE.exists():
            try:
                with open(COLLECTED_FILE, "r") as f:
                    self.collected_recipes = json.load(f)
                print(f"Loaded {self.clean_collected()} previously collected recipes")
            except Exception as e:
                log_error(f"Error loading collected recipes: {e}")
                print(f"Error loading collected recipes: {e}")
        else:
            with open(COLLECTED_FILE, "w") as f:
                json.dump({}, f, indent=2)

    def load_ignorelist(self):
        """Load ignore patterns from ignore.json file"""
        if IGNORE_FILE.exists():
            try:
                with open(IGNORE_FILE, "r") as f:
                    data = json.load(f)
                    self.ignore_patterns = data.get("ignore_links", [])
                if self.ignore_patterns:
                    print(
                        f"Loaded {len(self.ignore_patterns)} ignore patterns from ignore.json"
                    )
            except Exception as e:
                log_error(f"Error loading ignore list: {e}")
                self.ignore_patterns = []
        else:
            self.ignore_patterns = []

    def load_skiplist(self):
        """Load URLs to skip from skiplist file"""
        if SKIP_FILE.exists():
            try:
                with open(SKIP_FILE, "r") as f:
                    data = json.load(f)
                    self.skipped_urls = set(data.get("skipped_urls", []))
                if self.skipped_urls:
                    print(f"Loaded {len(self.skipped_urls)} URLs to skip from skiplist")
            except Exception as e:
                log_error(f"Error loading skiplist: {e}")
                self.skipped_urls = set()

    def init_database(self):
        """Initialize database and create table if not exists"""
        try:
            # Create database if it doesn't exist
            if not DB_FILE.exists():
                print(f"Creating database: {DB_FILE}")
            self.db_conn = sqlite3.connect(str(DB_FILE))
            cursor = self.db_conn.cursor()
            cursor.execute("""
                 CREATE TABLE IF NOT EXISTS recipes (
                     id INTEGER PRIMARY KEY AUTOINCREMENT,
                     name TEXT UNIQUE NOT NULL,
                     data TEXT NOT NULL,
                     added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                 )
             """)
            self.db_conn.commit()
            print(f"Database initialized: {DB_FILE}")
            # Import existing JSON files
            self.import_existing_json_files()
        except Exception as e:
            log_error(f"Error initializing database: {e}")

    def import_existing_json_files(self):
        """Import existing JSON files from output directory into database"""
        if self.db_conn is None:
            return
        try:
            cursor = self.db_conn.cursor()
            json_files = list(DATA_DIR.glob("*.json"))
            imported_count = 0
            for json_file in json_files:
                try:
                    # Remove .json extension from the name
                    name_without_ext = json_file.stem
                    cursor.execute(
                        "SELECT name FROM recipes WHERE name = ?",
                        (name_without_ext,),
                    )
                    if cursor.fetchone() is None:
                        # File not in database, import it
                        with open(json_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        cursor.execute(
                            "INSERT INTO recipes (name, data) VALUES (?, ?)",
                            (name_without_ext, json.dumps(data, ensure_ascii=False)),
                        )
                        imported_count += 1
                        print(f"Imported to database: {name_without_ext}")
                except Exception as e:
                    log_error(f"Error importing {json_file.name}: {e}")
            if imported_count > 0:
                self.db_conn.commit()
                print(f"Imported {imported_count} existing JSON files to database")
        except Exception as e:
            log_error(f"Error importing existing JSON files: {e}")

    def save_recipe_to_db(self, filename, data):
        """Save recipe data to database"""
        if self.db_conn is None:
            return
        try:
            cursor = self.db_conn.cursor()
            # Clean filename using stripClean
            clean_name = self.stripClean(filename)
            cursor.execute(
                "INSERT OR REPLACE INTO recipes (name, data) VALUES (?, ?)",
                (clean_name, json.dumps(data, ensure_ascii=False)),
            )
            self.db_conn.commit()
        except Exception as e:
            log_error(f"Error saving to database: {e}")

    def should_ignore(self, url):
        """Check if URL matches any ignore pattern"""
        for pattern in self.ignore_patterns:
            if pattern in url:
                return True
        return False

    def add_to_skiplist(self, url, error_msg=""):
        """Add a URL to the skiplist when it causes errors"""
        self.skipped_urls.add(url)
        try:
            data = {"skipped_urls": sorted(list(self.skipped_urls))}
            with open(SKIP_FILE, "w") as f:
                json.dump(data, f, indent=2)
            print(f"Added to skiplist: {url} (error: {error_msg})")
        except Exception as e:
            log_error(f"Error saving to skiplist: {e}")

    def save_progress(self):
        """Save current progress"""
        self.progress["last_update"] = datetime.now().isoformat()
        try:
            with open(RESUME_FILE, "w") as f:
                json.dump(self.progress, f, indent=2)
        except Exception as e:
            log_error(f"Error saving progress: {e}")

    def save_collected(self):
        """Save collected recipes list"""
        try:
            with open(COLLECTED_FILE, "w") as f:
                json.dump(self.collected_recipes, f, indent=2)
        except Exception as e:
            log_error(f"Error saving collected recipes: {e}")
 
    def clean_collected(self):
        """Cleanup duplicate entries for varying urls to get exact count"""
        newlist = {}
        seen = set()
        with open(COLLECTED_FILE, "r") as f:
            data = json.load(f)
            for url, vals in data.items():
                if vals["file"] not in seen:
                    newlist[url] = vals
                seen.add(vals["file"])
        return len(newlist)

    def clean_filename(self, name):
        cleaned = html.unescape(name)
        # Remove or replace invalid filename characters
        cleaned = re.sub(r'!;[<>:"/\\|?*]', "", cleaned)
        cleaned = cleaned.strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        return cleaned[:200]

    def _clean_html_entities(self, text):
        """Remove HTML entities from text fields"""
        if isinstance(text, str):
            return html.unescape(text)
        return text

    def extract_jsonld_data(self):
        """Extract recipe data from JSON-LD script tags"""
        recipes = []
        if self.driver is None:
            return recipes

        try:
            scripts = self.driver.find_elements(
                By.XPATH, '//script[@type="application/ld+json"]'
            )
        except Exception:
            return recipes

        for script in scripts:
            try:
                json_text = script.get_attribute("innerHTML")
                if not json_text or not isinstance(json_text, str):
                    continue
                data = json.loads(json_text)

                # Handle both single object and array
                if isinstance(data, list):
                    items = data
                elif isinstance(data, dict):
                    items = [data]
                else:
                    continue

                for item in items:
                    # Check if it's a Recipe
                    if isinstance(item, dict):
                        # Check by @type
                        item_type = item.get("@type", "")
                        if isinstance(item_type, list):
                            is_recipe = "Recipe" in item_type
                        else:
                            is_recipe = item_type == "Recipe"

                        if is_recipe:
                            recipes.append(item)

            except (json.JSONDecodeError, NoSuchElementException):
                continue

        return recipes

    def download_image(self, image_url, filename):
        """Download and save recipe image as WebP in two sizes: main (785x301) and thumb (267x200)"""
        try:
            # Validate and normalize URL
            if not image_url or not isinstance(image_url, str):
                return None

            if image_url.startswith("//"):
                image_url = "https:" + image_url
            elif image_url.startswith("/"):
                image_url = urljoin(BASE_URL, image_url)

            # Setup session with retry
            session = requests.Session()
            retry_strategy = Retry(
                total=3,
                backoff_factor=1,
                status_forcelist=[429, 500, 502, 503, 504],
            )
            adapter = HTTPAdapter(max_retries=retry_strategy)
            session.mount("http://", adapter)
            session.mount("https://", adapter)

            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            }
            response = session.get(image_url, headers=headers, timeout=30, stream=True)
            response.raise_for_status()

            # Process image with PIL
            from io import BytesIO

            try:
                from PIL import Image as PILImage
            except ImportError:
                print("Error: PIL (Pillow) is required for image processing")
                return None

            # Download image to memory
            img_data = BytesIO()
            for chunk in response.iter_content(chunk_size=8192):
                img_data.write(chunk)
            img_data.seek(0)

            # Open image
            img = PILImage.open(img_data)

            # Convert to RGB if necessary (for WebP compatibility)
            if img.mode in ("RGBA", "LA", "P"):
                # For transparent images, convert to RGB with white background
                background = PILImage.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                background.paste(
                    img, mask=img.split()[-1] if img.mode == "RGBA" else None
                )
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")

            width, height = img.size

            # Skip if too small (need at least the thumbnail size)
            if width < 267 or height < 200:
                print(f"Skipping image - too small: {width}x{height} (minimum 267x200)")
                return None

            # Generate WebP filenames
            base_name = Path(filename).stem
            webp_filename = f"{self.stripClean(base_name)}.webp"
            thumb_filename = f"{self.stripClean(base_name)}.webp"

            # Create main image resized to fit within 785x301
            main_img = img.copy()
            main_img.thumbnail((785, 301), PILImage.Resampling.LANCZOS)
            main_path = IMAGES_DIR / webp_filename
            main_img.save(main_path, "WEBP", quality=85, optimize=True)

            # Create thumbnail resized to fit within 267x200
            thumb_img = img.copy()
            thumb_img.thumbnail((267, 200), PILImage.Resampling.LANCZOS)
            thumb_path = THUMBS_DIR / thumb_filename
            thumb_img.save(thumb_path, "WEBP", quality=85, optimize=True)

            print(f"Saved main image: {main_path} ({main_img.size[0]}x{main_img.size[1]})")
            print(f"Saved thumbnail: {thumb_path} ({thumb_img.size[0]}x{thumb_img.size[1]})")

            return str(main_path)

        except Exception as e:
            print(f"Error downloading image {image_url}: {e}")
            return None

    def extract_recipe_info(self, recipe_data, page_url):
        """Extract structured recipe information from JSON-LD data"""
        recipe = {
            "name": self.stripClean(recipe_data.get("name", "")),
            "category": recipe_data.get("recipeCategory", []),
            "ingredients": [],
            "instructions": [],
            "href": f"{domhref}",
            "site": f"{domain}",
            "url": page_url,
            "image": True,
            "v": f"{verstr}",
            "extracted_at": datetime.now().isoformat(),
        }

        # Extract and clean ingredients
        ingredients = recipe_data.get("recipeIngredient", [])
        if isinstance(ingredients, list):
            for ingredient in ingredients:
                recipe["ingredients"].append(self._clean_html_entities(ingredient))

        # Extract image
        image_data = recipe_data.get("image", "")
        if isinstance(image_data, list) and len(image_data) > 0:
            image_data = image_data[0]

        if isinstance(image_data, dict):
            image_url = image_data.get("url", "")
        else:
            image_url = str(image_data)

        # Workaround for dumb shit
        global _tempimage
        _tempimage = image_url

        # Extract instructions
        instructions = recipe_data.get("recipeInstructions", [])
        if isinstance(instructions, list):
            for inst in instructions:
                if isinstance(inst, dict):
                    # Try to get text from HowToStep or other formats
                    text = inst.get("text", "")
                    if text:
                        recipe["instructions"].append(self._clean_html_entities(text))
                elif isinstance(inst, str):
                    recipe["instructions"].append(self._clean_html_entities(inst))

        return recipe

    def save_recipe(self, recipe_data, page_url):
        """Save recipe to JSON file"""
        recipe_name = recipe_data.get("name", "")
        if not recipe_name:
            print("Warning: Recipe has no name, skipping")
            return False

        # Clean recipe name for display (remove HTML entities)
        display_name = self._clean_html_entities(recipe_name)
        json_filename = display_name
        safe_name = display_name

        # Check if already collected
        if page_url in self.collected_recipes:
            print(f"Skipping already collected: {display_name}")
            return False

        json_filename = self.stripClean(json_filename)
        json_path = DATA_DIR / f"{json_filename}.json"
        recipe_info = self.extract_recipe_info(recipe_data, page_url)

        # Download image
        if _tempimage:
            # Generate WebP filename
            image_filename = f"{safe_name}.webp"
            print(f"Downloading image: {_tempimage}")
            saved_path = self.download_image(_tempimage, image_filename)

            if not saved_path:
                recipe_info["image"] = False

        # Save JSON
        try:
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(recipe_info, f, indent=2, ensure_ascii=False)
            # Mark as collected
            self.collected_recipes[page_url] = {
                "name": display_name,
                "file": json_filename,
                "collected_at": datetime.now().isoformat(),
            }
            self.save_collected()
            print(f"Saved recipe: {display_name} -> {json_filename}")
            print(f"Total Recipes: {self.clean_collected()}")

            # Save to database
            name_without_ext = Path(json_filename).stem
            self.save_recipe_to_db(name_without_ext, recipe_info)
            return True
        except Exception as e:
            log_error(f"Error saving recipe {display_name}: {e}")
            return False

    def is_recipe_url(self, url):
        """Determine if a URL likely points to a recipe page"""
        if not url or url in self.visited_urls:
            return False

        parsed = urlparse(url)
        path = parsed.path.lower()
        # The site may have recipes in various paths, so we try all internal links
        # and check for Recipe data on the page
        return True

    def find_links(self):
        """Find all internal links on current page"""
        links = []
        if self.driver is None:
            return links

        try:
            all_links = self.driver.find_elements(By.TAG_NAME, "a")
        except Exception:
            return links

        for link in all_links:
            try:
                href = link.get_attribute("href")
                if href and isinstance(href, str):
                    href = href.strip()
                    if self.is_valid_url(href):
                        links.append(href)
            except Exception:
                continue

        # Deduplicate
        return list(set(links))

    def is_valid_url(self, url):
        """Check if URL is valid and belongs to tasteofhome.com"""
        if not url or not isinstance(url, str):
            return False

        parsed = urlparse(url)
        if not parsed.netloc:
            return False

        # Must be from tasteofhome.com
        return "tasteofhome.com" in parsed.netloc

    def updateCrawl(self):
        print("=" * 60)
        print("Taste of Home Recipe Crawler")
        print("=" * 60)
        if self.full_run:
            print("Mode: Full Run")
        else:
            print("Mode: Resume Run")
        print(f"Starting URL: {BASE_URL}")
        print("Press 'x' + Enter to stop crawling")
        print("Or type 'get:<url>' to add a specific URL to the queue")
        print(f"Currently collected: {self.clean_collected()} recipes")
        print("=" * 60)
        return

    def crawl_page(self, url):
        """Crawl a single page"""
        if not self.running:
            return []

        if url in self.visited_urls:
            return []

        # Check if URL is in the skiplist
        if url in self.skipped_urls:
            print(f"Skipping URL (in skiplist): {url}")
            return []

        if self.driver is None:
            print("Error: WebDriver not initialized")
            return []

        print(f"\nCrawling: {url}")
        self.visited_urls.add(url)

        try:
            self.driver.get(url)
            time.sleep(2)  # Wait for page to load

            # Extract recipe data from JSON-LD
            recipe_data_list = self.extract_jsonld_data()
            new_recipes_found = 0

            for recipe_data in recipe_data_list:
                if self.save_recipe(recipe_data, url):
                    new_recipes_found += 1

            if new_recipes_found > 0:
                print(f"Found {new_recipes_found} recipe(s) on this page")

            # Save progress
            self.progress["last_url"] = url
            self.progress["total_collected"] = len(self.collected_recipes)
            self.save_progress()

            # Return all links found on page for further crawling
            return self.find_links()

        except Exception as e:
            error_msg = str(e)
            print(f"Error crawling {url}: {e}")

            # Check for Chrome driver errors that indicate the URL won't work
            if any(
                err in error_msg
                for err in [
                    "unknown error",
                    "ERR_NAME_NOT_RESOLVED",
                    "ERR_CONNECTION",
                    "ERR_TIMED_OUT",
                    "ERR_NETWORK_CHANGED",
                ]
            ):
                self.add_to_skiplist(url, error_msg)

            return []

    def start_crawl(self):
        os.system("cls" if os.name == "nt" else "clear")
        """Start the crawling process"""
        print("=" * 60)
        print("Taste of Home Recipe Crawler")
        print("=" * 60)
        if self.full_run:
            print("Full Run")
        else:
            print("Resume Run")
        print(f"Starting URL: {BASE_URL}")
        print("Press 'x' + Enter to stop crawling")
        print("Or type 'get: <url>' to add a specific URL to the queue")
        print(f"Loaded {self.clean_collected()} Recipes")
        print("=" * 60)

        # Start input monitoring thread
        self.input_thread = threading.Thread(
            target=self._input_thread_func, daemon=True
        )
        self.input_thread.start()
        self.setup_driver()

        # Initialize queue with starting URL or resume point
        if self.full_run:
            self.crawl_queue = [BASE_URL]
        else:
            self.crawl_queue = [self.progress.get("last_url") or BASE_URL]

        # Filter out skipped and ignored URLs from initial queue
        self.crawl_queue = [
            url
            for url in self.crawl_queue
            if url not in self.skipped_urls and not self.should_ignore(url)
        ]

        # If the resume URL was filtered out, fall back to BASE_URL
        if not self.crawl_queue:
            print("Warning: Resume URL was skipped/ignored. Starting from BASE_URL.")
            self.crawl_queue = [BASE_URL]

        visited_this_session = set()

        try:
            while self.crawl_queue and self.running:
                current_url = self.crawl_queue.pop(0)

                # Check for user input (non-blocking)
                if self.check_user_input():
                    print("User requested shutdown. Saving progress...")
                    self.save_progress()
                    break

                if (
                    current_url in visited_this_session
                    or current_url in self.visited_urls
                ):
                    continue

                visited_this_session.add(current_url)

                self.updateCrawl()

                # Crawl page
                new_links = self.crawl_page(current_url)

                # Add new links to queue (not visited already)
                for link in new_links:
                    if (
                        link not in visited_this_session
                        and link not in self.visited_urls
                        and link not in self.crawl_queue
                        and link not in self.skipped_urls
                        and not self.should_ignore(link)
                    ):
                        self.crawl_queue.append(link)

                # Small delay to be respectful
                time.sleep(1)

        except KeyboardInterrupt:
            print("\nShutdown requested. Saving progress...")
        finally:
            self.save_progress()
            self.shutdown()

        print(f"\nCrawl complete. Collected {self.clean_collected()} recipes total.")

    def shutdown(self):
        """Clean shutdown"""
        if self.driver:
            self.driver.quit()
        if self.db_conn:
            self.db_conn.close()
            print("Database connection closed.")
        self.save_progress()
        print("Crawler stopped.")

def main():
    parser = argparse.ArgumentParser(description="Crawl Taste of Home for recipes")
    parser.add_argument("--fullrun", action="store_true", help="Start from beginning instead of resuming")
    args = parser.parse_args()
    crawler = RecipeCrawler(full_run=args.fullrun)
    try:
        crawler.start_crawl()
    except Exception as e:
        print(f"Crawler error: {e}")
        crawler.shutdown()

if __name__ == "__main__":
    main()
