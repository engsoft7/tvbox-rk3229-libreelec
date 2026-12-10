"""Testes dos ajudantes de normalização e correspondência de canais do update_epg.py.

O update_epg.py faz rede e I/O no topo do módulo, então aqui carregamos só as
funções e tabelas puras, sem executá-lo.
"""
import ast
import pathlib
import types

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _carrega():
    origem = (RAIZ / "config" / "update_epg.py").read_text(encoding="utf-8")
    arvore = ast.parse(origem)
    mod = types.ModuleType("epg")
    for m in ("re", "unicodedata"):
        setattr(mod, m, __import__(m))
    manter_func = {"strip_city", "ascii_low", "norm", "norm_loose"}
    manter_nome = {"ALIASES", "EXCLUDE_LOOSE", "GROUP_DESC"}
    corpo = []
    for no in arvore.body:
        if isinstance(no, ast.FunctionDef) and no.name in manter_func:
            corpo.append(no)
        elif isinstance(no, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in manter_nome for t in no.targets
        ):
            corpo.append(no)
    exec(compile(ast.Module(body=corpo, type_ignores=[]), "<epg>", "exec"), mod.__dict__)
    return mod


E = _carrega()


def test_strip_city_remove_cidade_uf():
    assert E.strip_city("São Paulo/SP SBT") == "SBT"
    assert E.strip_city("SBT") == "SBT"


def test_ascii_low_sem_acento():
    assert E.ascii_low("Programação Ã") == "programacao a"


def test_norm_tira_qualidade_e_simbolos():
    assert E.norm("Globo HD") == "globo"
    assert E.norm("Record TV (BR) [720p]") == "recordtv"
    # norm mantém "tv"; norm_loose tira
    assert "tv" in E.norm("TV Cultura")
    assert "tv" not in E.norm_loose("TV Cultura")


def test_norm_mesmo_resultado_para_variantes():
    assert E.norm("SBT HD") == E.norm("SBT  sd")
    assert E.norm_loose("Canal Pluto Filmes") == E.norm_loose("Filmes")


def test_aliases_sao_ids_nao_vazios():
    assert E.ALIASES["record"] == "Record.TV.br"
    assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in E.ALIASES.items())


def test_group_desc_tem_titulo_e_descricao():
    for chave, valor in E.GROUP_DESC.items():
        assert isinstance(valor, tuple) and len(valor) == 2
        assert all(valor)
