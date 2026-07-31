
import json
from config import config
from utils.logger import logger


def _load_graph() -> dict:
    """Load the knowledge graph, returning {} on any failure (never crash import)."""
    try:
        with open(config.get("database.knowledge_graph_path"), encoding="utf-8") as f:
            data = json.load(f)
        logger.info(f"Knowledge graph loaded with {len(data)} entries")
        return data
    except FileNotFoundError:
        logger.error("Knowledge graph file not found")
    except json.JSONDecodeError as e:
        logger.error(f"Error parsing knowledge graph: {e}")
    except Exception as e:
        logger.error(f"Unexpected error loading knowledge graph: {e}")
    return {}


GRAPH = _load_graph()


def reload_graph():
    """Re-read knowledge_graph.json into memory (after a CRUD edit)."""
    global GRAPH
    GRAPH = _load_graph()

def search_graph(code, doc_type=None, brand=None, model=None):
    try:
        if not code or not code.strip():
            logger.warning("Empty graph code provided")
            return None

        result = GRAPH.get(code)
        if result is None:
            logger.log_search_result("GRAPH", code, 0)
            return None

        # Filter by doc_type/brand/model if provided. Graph entries often carry
        # NO scope fields (knowledge_manager._sanitize_graph_entry doesn't store
        # them), so an entry whose scope field is empty is treated as a WILDCARD
        # that matches any scope — otherwise every graph hit is dropped in a
        # controller-scoped chat (the field would always be "" != the scope).
        if doc_type or brand or model:
            if isinstance(result, dict):
                if doc_type and result.get("doc_type") and result.get("doc_type") != doc_type:
                    logger.log_search_result("GRAPH", code, 0)
                    return None
                if brand and result.get("brand") and result.get("brand") != brand:
                    logger.log_search_result("GRAPH", code, 0)
                    return None
                if model and result.get("model") and result.get("model") != model:
                    logger.log_search_result("GRAPH", code, 0)
                    return None

        logger.log_search_result("GRAPH", code, len(str(result)) if result else 0)
        return result

    except Exception as e:
        logger.error(f"Error in search_graph: {e}")
        return None
