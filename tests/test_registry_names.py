"""Name normalisation and similarity (Telugu–English transliteration variants)."""
import pytest

from llw.registry.names import (name_kind, name_similarity, normalise_name, translit_key, village_similarity)


@pytest.mark.parametrize("raw,expected", [
    ("Pedda Cheruvu", "pedda"),
    ("  PEDDA   cheruvu ", "pedda"),
    ("Mothukula Kunta", "mothukula"),
    ("Ralakunta", "rala"),                       # generic word glued to the name
    ("VuraCheruvu", "vura"),                     # CamelCase glued
    ("Kameen Cheruvu(583)", "kameen"),           # survey number in brackets dropped
    ("Fox Sagar (Kotta Cheruvu)", "fox sagar kotta"),
    ("Shamirpet Lake", "shamirpet"),
    ("Nalla Pond", "nalla"),
    ("Kunta", ""),                               # purely generic
    ("Tank", ""),
    (" ", ""),
    (None, ""),
])
def test_normalise_name(raw, expected):
    assert normalise_name(raw) == expected


def test_translit_key_folds_common_romanisation_variants():
    assert translit_key("Oora Cheruvu") == translit_key("Vura Cheruvu") == translit_key("Ura Cheru")
    assert translit_key("Pedha cheruvu") == translit_key("Pedda Cheruvu")
    assert translit_key("Manne Vani Kunta") == translit_key("Mannevani Kunta")
    assert translit_key("Kotha Kunta") == translit_key("Kotta Kunta")


def test_name_similarity_missing_is_none_not_zero():
    assert name_similarity("Kunta", "Pedda Cheruvu") is None
    assert name_similarity(None, "Pedda Cheruvu") is None
    assert name_similarity(" ", "Pedda Cheruvu") is None


def test_name_similarity_values():
    assert name_similarity("Ram Reddy Kunta", "Ramreddy Kunta") == 1.0
    assert name_similarity("Oora Cheruvu", "Uracheruvu") == 1.0
    # alias in brackets is used
    assert name_similarity("Nalla Cheruvu (Yellamma cheruvu)", "Yellama Cheruvu") == 1.0
    # different tanks stay low
    assert name_similarity("Pedda Cheruvu", "Gotla Cheruvu") < 0.5
    # same specific word but cheruvu vs kunta → mild kind penalty, still < 0.9 (not auto-accepted for HMDA)
    s = name_similarity("Nalla Cheru", "Nalla Kunta")
    assert 0.8 <= s < 0.9


def test_name_kind():
    assert name_kind("Rajamma Kunta") == "KUNTA"
    assert name_kind("Ralakunta") == "KUNTA"
    assert name_kind("Pedda Cheru") == "TANK"
    assert name_kind("Hussain Sagar") is None


def test_village_similarity_handles_suffix_and_spacing_variants():
    assert village_similarity("Mandaipally", "Mandaipalle") == 1.0
    assert village_similarity("Bolle Palle", "Bollepalle") == 1.0
    assert village_similarity("Doolapally", "Dulapalle") == 1.0
    assert village_similarity("Nanakaramguda", "NANAKRAMGUDA") > 0.9
    assert village_similarity("Mirzapur", "Timmapur") < 0.8
    assert village_similarity("", "Timmapur") is None
