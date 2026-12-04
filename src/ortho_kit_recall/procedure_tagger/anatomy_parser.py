"""骨科术式词典、解剖部位与内植物规格解析引擎。"""

from __future__ import annotations

import math
import re

from .contracts import ProcedureRequisition, TaggedProcedure, TaggingDiagnostics

ANATOMY_LEXICON: dict[str, tuple[str, ...]] = {
    "hip": ("全髋", "髋关节", "股骨颈", "股骨头", "髋臼", "tha", "生物柄"),
    "knee": ("全膝", "膝关节", "膝骨关节", "单髁", "胫骨平台", "tka", "uka", "后稳定", "后叉韧带"),
    "lumbar": ("腰椎", "椎弓根", "椎间融合", "椎管狭窄", "腰椎滑脱", "plif", "tlif", "l4", "l5"),
    "cervical": ("颈椎", "颈前路", "acdf", "零切迹"),
    "thoracic": ("胸椎", "胸腰椎"),
    "femur": ("股骨远端", "股骨干", "股骨髁", "股骨骨折"),
    "tibia": ("胫骨", "胫骨干", "交锁髓内钉", "髓内钉"),
    "shoulder": ("肩袖", "肩关节", "锚钉", "肩峰", "双排缝合"),
    "ankle": ("踝关节", "距下关节", "踝部", "三踝"),
    "pelvis": ("骨盆", "骨盆骨折", "骨盆重建", "骶髂"),
}

MATERIAL_LEXICON: dict[str, tuple[str, ...]] = {
    "titanium": ("钛合金", "钛棒", "钛板", "生物型", "纯钛"),
    "ceramic": ("陶瓷", "陶对陶", "陶瓷球头"),
    "cobalt_chrome": ("钴铬钼", "钴铬", "金属假体"),
    "peek": ("peek", "聚醚醚酮", "缝线锚钉", "融合器"),
}

FAMILY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("revision_arthroplasty", ("翻修", "松动", "组配长柄", "骨缺损", "再置换")),
    ("arthroplasty", ("置换", "假体", "tha", "tka", "uka", "全髋", "全膝", "单髁")),
    ("spinal_fixation", ("椎弓根", "椎间融合", "plif", "tlif", "acdf", "腰椎", "颈椎", "胸椎")),
    ("sports_medicine", ("关节镜", "肩袖", "锚钉", "半月板", "韧带重建")),
    ("trauma_fixation", ("骨折", "锁定钢板", "髓内钉", "orif", "切开复位", "闭合复位", "内固定", "融合锁定")),
)

NON_ORTHO_OOD_TERMS: tuple[str, ...] = (
    "主动脉瓣",
    "心脏瓣膜",
    "tavr",
    "冠脉支架",
    "冠状动脉",
    "起搏器",
    "颅脑",
    "脑深部电极",
    "人工晶体",
    "白内障",
    "消化道支架",
    "胆道支架",
    "肾透析",
    "血液透析",
)

STOP_TOKENS = frozenset({"手术", "治疗", "患者", "申请", "使用", "进行", "及", "与", "的", "术"})
MM_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:mm|毫米)", re.IGNORECASE)
ASCII_TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9\-_]{1,}")
CJK_RUN_PATTERN = re.compile(r"[\u4e00-\u9fa5]{2,}")


class OrthoAnatomyParser:
    """解析手术室非结构化术式文本并映射为标准骨科标签和 8 维临床特征向量。"""

    def __init__(self) -> None:
        self._anatomy_index = {
            site: tuple(term.lower() for term in terms)
            for site, terms in ANATOMY_LEXICON.items()
        }
        self._material_index = {
            mat: tuple(term.lower() for term in terms)
            for mat, terms in MATERIAL_LEXICON.items()
        }

    def extract_laterality(self, text: str) -> str:
        lowered = text.lower()
        if any(marker in lowered for marker in ("双侧", "双膝", "双髋", "bilateral")):
            return "bilateral"
        if any(marker in lowered for marker in ("左侧", "左股", "左膝", "左髋", "左踝", "左肩", "left")):
            return "left"
        if any(marker in lowered for marker in ("右侧", "右股", "右膝", "右髋", "右踝", "右肩", "right")):
            return "right"
        return "unspecified"

    def extract_mm_specs(self, text: str) -> tuple[float, ...]:
        values: list[float] = []
        for match in MM_PATTERN.finditer(text):
            val = float(match.group(1))
            if 0.5 <= val <= 600.0:
                values.append(val)
        return tuple(values)

    def detect_anatomy(self, lowered: str) -> tuple[str, tuple[str, ...], float]:
        best_site = "unknown"
        best_hits: list[str] = []
        best_score = 0.0
        for site, terms in self._anatomy_index.items():
            hits = [term for term in terms if term in lowered]
            if not hits:
                continue
            score = sum(len(term) for term in hits) + 1.5 * len(hits)
            if score > best_score:
                best_score = score
                best_site = site
                best_hits = hits
        if best_site == "unknown":
            return "unknown", (), 0.0
        confidence = min(1.0, 0.35 + 0.22 * len(best_hits))
        return best_site, tuple(sorted(set(best_hits))), confidence

    def detect_materials(self, lowered: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        found_mats: list[str] = []
        hit_terms: list[str] = []
        for mat, terms in self._material_index.items():
            hits = [term for term in terms if term in lowered]
            if hits:
                found_mats.append(mat)
                hit_terms.extend(hits)
        return tuple(found_mats), tuple(sorted(set(hit_terms)))

    def detect_family(self, lowered: str) -> tuple[str, bool]:
        is_revision = any(k in lowered for k in ("翻修", "再置换", "松动", "revision"))
        for family, markers in FAMILY_RULES:
            if any(marker in lowered for marker in markers):
                return family, is_revision
        return "unknown", is_revision

    def tokenize(self, text: str, anatomy: str, materials: tuple[str, ...], family: str) -> tuple[str, ...]:
        lowered = text.lower()
        tokens: list[str] = []
        seen: set[str] = set()

        def push(tok: str) -> None:
            clean = tok.strip().lower()
            if clean and clean not in STOP_TOKENS and clean not in seen:
                seen.add(clean)
                tokens.append(clean)

        for match in ASCII_TOKEN_PATTERN.findall(lowered):
            push(match)

        for term_group in ANATOMY_LEXICON.values():
            for term in term_group:
                if term in lowered:
                    push(term)
        for term_group in MATERIAL_LEXICON.values():
            for term in term_group:
                if term in lowered:
                    push(term)
        for _, markers in FAMILY_RULES:
            for marker in markers:
                if marker in lowered:
                    push(marker)

        for run in CJK_RUN_PATTERN.findall(text):
            if len(run) <= 4:
                push(run)
            for idx in range(len(run) - 1):
                push(run[idx : idx + 2])

        if anatomy != "unknown":
            push(anatomy)
        if family != "unknown":
            push(family)
        for mat in materials:
            push(mat)

        return tuple(tokens)

    def build_clinical_vector(
        self,
        anatomy: str,
        family: str,
        materials: tuple[str, ...],
        is_revision: bool,
        in_domain: bool,
    ) -> tuple[float, ...]:
        """构建与手术包目录一致的 8 维临床适配向量。"""
        if not in_domain:
            return (0.02, 0.02, 0.02, 0.02, 0.02, 0.05, 0.05, 0.05)

        vec = [0.05, 0.05, 0.05, 0.05, 0.05, 0.25, 0.15, 0.18]
        if anatomy == "hip":
            vec[0] = 0.96
        elif anatomy == "knee":
            vec[1] = 0.96
        elif anatomy in {"lumbar", "cervical", "thoracic"}:
            vec[2] = 0.96
        elif anatomy in {"femur", "tibia", "ankle", "pelvis"}:
            vec[3] = 0.95
        elif anatomy == "shoulder":
            vec[4] = 0.97

        if family == "trauma_fixation":
            vec[3] = max(vec[3], 0.90)
        elif family == "spinal_fixation":
            vec[2] = max(vec[2], 0.92)
        elif family == "sports_medicine":
            vec[4] = max(vec[4], 0.94)

        if "titanium" in materials:
            vec[5] = 0.92
        if "ceramic" in materials or "cobalt_chrome" in materials:
            vec[6] = 0.92
        if "peek" in materials:
            vec[5] = max(vec[5], 0.40)
            vec[6] = min(vec[6], 0.12)

        vec[7] = 0.92 if is_revision else 0.20

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return tuple(vec)

    def parse(self, requisition: ProcedureRequisition) -> TaggedProcedure:
        text = requisition.procedure_text.strip()
        lowered = text.lower()
        ood_hits = tuple(term for term in NON_ORTHO_OOD_TERMS if term in lowered)
        anatomy, anatomy_hits, anatomy_conf = self.detect_anatomy(lowered)
        materials, mat_hits = self.detect_materials(lowered)
        family, is_revision = self.detect_family(lowered)
        laterality = self.extract_laterality(text)
        extracted_mm = self.extract_mm_specs(text)

        in_domain = (len(ood_hits) == 0) and (anatomy != "unknown" or family != "unknown")
        if ood_hits and anatomy == "unknown":
            in_domain = False
            anatomy_conf = 0.0

        spec_mm = requisition.requested_spec_mm
        if spec_mm is None and extracted_mm:
            spec_mm = extracted_mm[0]

        tokens = self.tokenize(text, anatomy, materials, family)
        vector = self.build_clinical_vector(anatomy, family, materials, is_revision, in_domain)

        diagnostics = TaggingDiagnostics(
            matched_anatomy_terms=anatomy_hits,
            matched_material_terms=mat_hits,
            out_of_domain_terms=ood_hits,
            extracted_mm_values=extracted_mm,
            anatomy_confidence=anatomy_conf,
        )
        return TaggedProcedure(
            requisition_id=requisition.requisition_id,
            raw_text=text,
            anatomy=anatomy,
            laterality=laterality,
            procedure_family=family,
            materials=materials,
            is_revision=is_revision,
            normalized_tokens=tokens,
            clinical_vector=vector,
            requested_spec_mm=spec_mm,
            in_domain_orthopedics=in_domain,
            diagnostics=diagnostics,
        )
