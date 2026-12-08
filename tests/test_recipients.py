from budget_rag.recipients import canonical_recipient, find_recipient, name_key

DIPLOMAT = "Дипломат байгууллагын үйлчилгээ эрхлэх газар"
MINISTRY = "Соёл, спорт, аялал жуулчлал, залуучуудын яам"


def test_name_key_ignores_case_and_spaces():
    assert name_key("ЗГБНҮГазар") == name_key("  ЗГБНҮГАЗАР ")


def test_known_abbreviations_map_to_full_name():
    assert canonical_recipient("ДБҮЭГ") == DIPLOMAT
    assert canonical_recipient("ДБҮЭГазар") == DIPLOMAT
    assert canonical_recipient("ССАЖЗЯам") == MINISTRY


def test_separate_fund_is_not_merged_with_ministry():
    assert canonical_recipient("ССАЖЗЯ Ахмадын сан") == "ССАЖЗЯ Ахмадын сан"


def test_unknown_name_is_kept_as_written():
    assert canonical_recipient("Кореа фасад  ХХК") == "Кореа фасад ХХК"


def test_find_recipient_with_mongolian_case_ending():
    question = "2025 онд Дипломат байгууллагын үйлчилгээ эрхлэх газарт нийт хэдэн төгрөг шилжүүлсэн бэ?"
    assert find_recipient(question, [DIPLOMAT, "Сангийн яам"]) == DIPLOMAT


def test_find_recipient_by_abbreviation():
    assert find_recipient("ДБҮЭГ-т хэдэн төгрөг төлсөн бэ?", [DIPLOMAT]) == DIPLOMAT


def test_find_recipient_returns_none_when_not_mentioned():
    assert find_recipient("Сангийн яамны нийт дүн?", [DIPLOMAT]) is None
