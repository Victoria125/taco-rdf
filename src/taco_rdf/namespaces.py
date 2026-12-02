from __future__ import annotations

from pathlib import Path

from rdflib import Namespace, URIRef
from rdflib.namespace import DCAT, DCTERMS, FOAF, OWL, PROV, RDF, RDFS, SKOS, XSD

BASE = "https://w3id.org/taco-rdf/"

TACO = Namespace(BASE + "vocab#")
ID = Namespace(BASE + "id/")

QUDT = Namespace("http://qudt.org/schema/qudt/")
UNIT = Namespace("http://qudt.org/vocab/unit/")
ODRL = Namespace("http://www.w3.org/ns/odrl/2/")
OBO = Namespace("http://purl.obolibrary.org/obo/")
SH = Namespace("http://www.w3.org/ns/shacl#")
FIO = Namespace("http://www.foodvoc.org/resource/fio#")
# NICE-Food's terms: Ontology of units of Measure 2.0, and NEVO's nutrients as NICE-Food mints them.
OM = Namespace("http://www.ontology-of-units-of-measure.org/resource/om-2/")
NEVONUT = Namespace("https://data.rivm.nl/data/nvip/bigfood/nevo/nutrient#")
# The tables each food item is a version of (dcterms:isVersionOf), in TACO's NICE-Food export and NICE-Food's.
TACO_SOURCE = URIRef("https://nepa.unicamp.br/tabela-brasileira-de-composicao-de-alimentos-4a-edicao/")
NEVO_SOURCE = URIRef("https://www.rivm.nl/nederlands-voedingsstoffenbestand")
# SSSOM, the OBO Foundry's standard for mapping sets, and the vocabulary its mapping justifications come from.
SSSOM = Namespace("https://w3id.org/sssom/")
SEMAPV = Namespace("https://w3id.org/semapv/vocab/")

PREFIXES = {
    "taco": TACO,
    "tacoid": ID,
    "skos": SKOS,
    "dcterms": DCTERMS,
    "dcat": DCAT,
    "prov": PROV,
    "foaf": FOAF,
    "qudt": QUDT,
    "unit": UNIT,
    "odrl": ODRL,
    "obo": OBO,
    "fio": FIO,
    "owl": OWL,
    "rdfs": RDFS,
    "xsd": XSD,
}

ROOT = Path(__file__).resolve().parents[2]
RAW_XLS = ROOT / "data" / "raw" / "original-Taco_4a_edicao_2011.xls"
CORRECTIONS_DIR = ROOT / "data" / "corrections"
ALIGNMENTS_CSV = ROOT / "data" / "alignment" / "alignments.csv"
FOOD_NAMES_EN = ROOT / "data" / "labels" / "food_names_en.csv"
ONTOLOGY_TTL = ROOT / "ontology" / "taco.ttl"
FOODON_MODULE_TTL = ROOT / "ontology" / "imports" / "foodon-module.ttl"
FOODON_CLASSES = ROOT / "ontology" / "imports" / "foodon-classes.tsv"
CDNO_MODULE_TTL = ROOT / "ontology" / "imports" / "cdno-module.ttl"
REVIEW_DIR = ROOT / "data" / "alignment" / "review"
SHAPES_DIR = ROOT / "shapes"
POLICY_TTL = ROOT / "policies" / "taco-attribution-policy.ttl"
QUERIES_DIR = ROOT / "queries"
BUILD_DIR = ROOT / "build"
GRAPH_TTL = BUILD_DIR / "taco.ttl"

__all__ = [
    "ALIGNMENTS_CSV",
    "BASE",
    "BUILD_DIR",
    "CDNO_MODULE_TTL",
    "CORRECTIONS_DIR",
    "DCAT",
    "DCTERMS",
    "FIO",
    "FOAF",
    "FOODON_CLASSES",
    "FOODON_MODULE_TTL",
    "FOOD_NAMES_EN",
    "GRAPH_TTL",
    "ID",
    "NEVONUT",
    "NEVO_SOURCE",
    "OBO",
    "ODRL",
    "OM",
    "ONTOLOGY_TTL",
    "OWL",
    "POLICY_TTL",
    "PREFIXES",
    "PROV",
    "QUDT",
    "QUERIES_DIR",
    "RAW_XLS",
    "RDF",
    "RDFS",
    "REVIEW_DIR",
    "ROOT",
    "SEMAPV",
    "SH",
    "SHAPES_DIR",
    "SKOS",
    "SSSOM",
    "TACO",
    "TACO_SOURCE",
    "UNIT",
    "XSD",
]
