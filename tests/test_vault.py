from splitbrain.vault import Vault


def test_vault_commitment_tokens_and_epoch_rotation(tmp_path):
    case_dir = tmp_path / "case"
    vault = Vault.open(case_dir)

    c1 = vault.get_or_create("handle", "xx2232sj")
    c2 = vault.get_or_create("handle", " XX2232SJ ")
    assert c1 == c2

    c_person = vault.get_or_create("person", "Луминица Брынза")
    assert c1 != c_person

    token = vault.token_for(c1)
    assert len(token) == 10
    assert "xx2232" not in token.lower()
    assert vault.resolve_token(token) == c1
    assert vault.resolve_commitment(c1) == ("handle", "xx2232sj")
    assert vault.token_for(c1) == token
    vault.close()

    reopened = Vault.open(case_dir)
    assert reopened.token_for(c1) == token

    epoch2 = reopened.rotate_epoch()
    assert epoch2 == 2
    token2 = reopened.token_for(c1)
    assert token2 != token
    assert reopened.resolve_token(token, epoch=1) == c1
    assert reopened.resolve_token(token2) == c1
    assert reopened.token_belongs(token, c1)
    reopened.close()
