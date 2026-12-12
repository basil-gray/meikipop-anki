# src/ocr/ocr.py
import ast
import importlib
import inspect
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Type, Optional

from src.config.config import config
from src.ocr.interface import OcrProvider

DEFAULT_PROVIDER_NAME = "Google Lens"

logger = logging.getLogger(__name__)  # Get the logger

class OcrProcessor(threading.Thread):
    def __init__(self, shared_state):
        super().__init__(daemon=True, name="OcrProcessor")
        self.shared_state = shared_state
        self.ocr_backend: Optional[OcrProvider] = None

        # provider NAME -> module name; modules are only imported when a provider is used, so that
        # e.g. onnxruntime isn't loaded at startup unless meikiocr is the selected provider
        self.available_providers: Dict[str, str] = self._discover_providers()
        if not self.available_providers:
            logger.critical("No OCR providers found! The application cannot continue.")
            sys.exit(1)

        self._load_provider_from_config()

    def run(self):
        logger.debug("OCR thread started.")
        while self.shared_state.running:
            try:
                screenshot = self.shared_state.ocr_queue.get()
                if not self.shared_state.running: break

                logger.debug("OCR: Triggered!")

                start_time = time.perf_counter()
                ocr_result = self.ocr_backend.scan(screenshot)
                logger.info(
                    f"{self.ocr_backend.NAME} found {len(ocr_result) if ocr_result else 0} paragraphs in {(time.perf_counter() - start_time):.3f}s.")
                # todo keep last ocr result?

                self.shared_state.hit_scan_queue.put((True, ocr_result))
            except:
                logger.exception("An unexpected error occurred in the ocr loop. Continuing...")
            finally:
                if config.auto_scan_mode:
                    self.shared_state.screenshot_trigger_event.set()
        logger.debug("OCR thread stopped.")

    # todo combine methods?
    def switch_provider(self, provider_name: str):
        if self.ocr_backend and provider_name == self.ocr_backend.NAME:
            return

        if provider_name in self.available_providers:
            logger.info(f"Switching OCR provider to '{provider_name}'...")
            try:
                self.ocr_backend = self._get_provider_class(provider_name)()
                logger.info(f"Successfully switched OCR provider to '{self.ocr_backend.NAME}'")
                if config.auto_scan_mode:
                    self.shared_state.hit_scan_queue.put((True, None))
                    self.shared_state.screenshot_trigger_event.set()
            except Exception as e:
                logger.error(f"Failed to instantiate provider '{provider_name}': {e}", exc_info=True)
                self.ocr_backend = None
        else:
            logger.error(f"Attempted to switch to an unknown provider: '{provider_name}'")

    def _load_provider_from_config(self):
        configured_provider_name = config.ocr_provider
        default_provider_name = DEFAULT_PROVIDER_NAME

        provider_to_load_name = configured_provider_name

        if configured_provider_name not in self.available_providers:
            logger.warning(
                f"Configured OCR provider '{configured_provider_name}' not found. "
                f"Falling back to default provider '{default_provider_name}'."
            )
            provider_to_load_name = default_provider_name

        if provider_to_load_name not in self.available_providers:
            fallback_provider_name = list(self.available_providers.keys())[0]
            logger.warning(
                f"Default OCR provider '{provider_to_load_name}' not found. "
                f"Falling back to first available provider: '{fallback_provider_name}'."
            )
            provider_to_load_name = fallback_provider_name

        config.ocr_provider = provider_to_load_name

        try:
            try:
                provider_class = self._get_provider_class(provider_to_load_name)
            except ImportError as e:
                if provider_to_load_name == default_provider_name or default_provider_name not in self.available_providers:
                    raise
                logger.warning(f"Could not import OCR provider '{provider_to_load_name}': {e}. "
                               f"Falling back to default provider '{default_provider_name}'.")
                provider_to_load_name = config.ocr_provider = default_provider_name
                provider_class = self._get_provider_class(provider_to_load_name)
            self.ocr_backend = provider_class()
            logger.info(f"Initialized OCR with '{self.ocr_backend.NAME}' provider.")
        except Exception as e:
            logger.critical(f"Failed to instantiate provider '{provider_to_load_name}' on startup: {e}", exc_info=True)
            self.ocr_backend = None
            sys.exit(1)

    def _get_provider_class(self, provider_name: str) -> Type[OcrProvider]:
        module = importlib.import_module(self.available_providers[provider_name])
        for _, obj_class in inspect.getmembers(module, inspect.isclass):
            if (issubclass(obj_class, OcrProvider) and obj_class is not OcrProvider
                    and not inspect.isabstract(obj_class) and obj_class.NAME == provider_name):
                return obj_class
        raise ImportError(f"No provider class named '{provider_name}' in {module.__name__}")

    @staticmethod
    def _read_provider_names(package_dir: Path) -> list:
        """Finds `NAME = "..."` class attributes in a provider package without importing it."""
        names = []
        for py_file in package_dir.glob("*.py"):
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                for stmt in node.body:
                    if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                            and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "NAME"
                            and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)):
                        names.append(stmt.value.value)
        return names

    def _discover_providers(self) -> Dict[str, str]:
        providers: Dict[str, str] = {}
        providers_path = Path(__file__).parent / "providers" if getattr(sys, 'frozen', True) else Path(
            sys._MEIPASS) / "src" / "ocr" / "providers"

        logger.debug(f"Scanning for providers in: {providers_path}")
        for subdir in providers_path.iterdir():
            if subdir.is_dir() and (subdir / "__init__.py").exists():
                module_name = f"src.ocr.providers.{subdir.name}"
                names = self._read_provider_names(subdir)
                if not names:
                    # couldn't find the name statically, fall back to importing the package
                    try:
                        provider_module = importlib.import_module(module_name)
                    except ImportError as e:
                        logger.warning(f"Could not import or inspect provider '{subdir.name}': {e}")
                        continue
                    names = [cls.NAME for _, cls in inspect.getmembers(provider_module, inspect.isclass)
                             if issubclass(cls, OcrProvider) and cls is not OcrProvider
                             and not inspect.isabstract(cls)]
                for name in names:
                    providers[name] = module_name
                    logger.debug(f" -> Discovered provider: '{name}'")
        return providers
