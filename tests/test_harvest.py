"""The deterministic harvest on markdown shaped like marker's output without an LLM pass.

Verra and CLEAR print an equation's label as `(N)` beside the formula, not as `Eq. N`, and
their parameter boxes open with `Data / Parameter` instead of Gold Standard's `Parameter ID`.
These cases come from what marker wrote for VM0032 v1.0 and the CLEAR methodology (Aug 2025).
"""

from dgz.harvest import harvest_equations, harvest_parameters, numbering_holes


def numbers(markdown):
    return [e["number"] for e in harvest_equations(markdown, "doc", [])]


def test_label_at_the_end_of_a_formula_line():
    assert numbers("ܯܧܤ ൌ ෍൫ܤܰ ஼ൈ ܨܧܯܦሺܹ௖ሻ൯ ൈ 365 ൈ 6.26ݔ10ି଻ - (1)\n") == ["1"]


def test_label_alone_on_a_line_or_heading_or_table_cell():
    md = "text\n(2)\n\n## (5)\n\n| LEt =LDt +LMt | - | (16) |\n"
    assert numbers(md) == ["2", "5", "16"]


def test_label_after_the_formula_followed_by_where_or_margin_line_numbers():
    md = ("𝐵𝐸𝑦 = ∑ (𝐸𝐶 × 𝐸𝐹) + ∑ 𝑈𝐸 (17) Where:\n"
          "𝐸𝐶 = 𝐻𝑠 × 𝑛𝑡𝐸𝐶 (18) 1310 𝑃𝑇𝐷 = 𝛹𝑦 × ∑ 𝐷𝑎𝑦𝑠 (19) 1311 1312\n")
    assert numbers(md) == ["17", "18", "19"]


def test_citation_lists():
    md = "are calculated using Equations (2), (3) and (27), based on the mean, as shown in Equation (15).\n"
    assert numbers(md) == ["2", "3", "15", "27"]


def test_bibliography_and_prose_enumerations_are_not_labels():
    md = ("Conant, R. Global Change Biology, 2009. 15(12): p. 2981-3000.\n"
          "mechanism methodologies: (1) the existing actual or historical emissions approach, and (2) the BAT approach\n")
    assert numbers(md) == []


def test_verra_parameter_box():
    md = ("| Data / Parameter | PAm,g |\n"
          "|---|---|\n"
          "| Data unit | ha |\n"
          "| Description | Project area in stratum m |\n"
          "| Source of data | GIS |\n"
          "\n"
          "| Data / Parameter | Wc,t |\n"
          "| Data unit | kg |\n")
    params = harvest_parameters(md, "doc", [])
    assert [(p["code"], p["unit"], p["description"]) for p in params] == [
        ("PAm,g", "ha", "Project area in stratum m"),
        ("Wc,t", "kg", ""),
    ]


def test_math_italic_symbols_are_normalised():
    md = "| Data / parameter | 𝐵𝐸𝑦 |\n| Data unit | tCO2e |\n"
    assert [p["code"] for p in harvest_parameters(md, "doc", [])] == ["BEy"]


def test_holes_in_the_numbering_name_the_pages_to_read():
    found = [{"number": "10", "page": 32, "doc": "m"}, {"number": "13", "page": 33, "doc": "m"},
             {"number": "14a", "page": 34, "doc": "m"}, {"number": "15", "page": 35, "doc": "m"}]
    holes = numbering_holes(found)
    assert [(h["number"], h["after"], h["before"], h["after_page"], h["before_page"]) for h in holes] == [
        ("11", "10", "13", 32, 33), ("12", "10", "13", 32, 33), ("14", "13", "15", 33, 35)]


def test_gold_standard_table_is_read_once():
    md = ("| Parameter ID | P1 |\n"
          "| Data/parameter: | Baseline fuel consumption |\n"
          "| Data unit: | t/yr |\n")
    params = harvest_parameters(md, "doc", [])
    assert [(p["code"], p["name"]) for p in params] == [("P1", "Baseline fuel consumption")]
