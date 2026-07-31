from utils.patterns import ERROR_CODE_RX


def test_error_code_rx_matches():
    assert ERROR_CODE_RX.findall("E1035 and D0005 fault") == ["E1035", "D0005"]


def test_error_code_rx_ignores_bare_numbers():
    assert ERROR_CODE_RX.findall("ทุก 1000 ชม เครื่อง 204") == []
