"""Live TCP smoke checks for the interactive dashboard's actual Phase 9 backend."""
from web_dashboard import Lab


def verify(mode, commands, expected_departure, expected_hold):
    lab = Lab(mode)
    for action in commands:
        result = lab.action(action)
        assert result['ok'], f"{mode}: {action} -> {result.get('error')}"
    state = lab.state()
    assert state['buses'][0]['authorized_departure'] == expected_departure, state['buses'][0]
    assert (state['hold']['state'] if state['hold'] else None) == expected_hold, state['hold']
    assert state['registered_buses'] == 2, state['registered_buses']
    print(f'PASS {mode:14s} steps={len(commands)} hold={expected_hold} departure={expected_departure}')


if __name__ == '__main__':
    verify('approved', ['discover','delay','handover','query','release'], '08:16', 'RELEASED')
    verify('lost-response', ['discover','delay','handover','query','release'], '08:16', 'RELEASED')
    verify('rejected', ['discover','delay'], '08:15', None)
    verify('silent', ['discover','delay'], '08:15', 'PENDING')
    verify('approved', ['discover','delay','late_eta'], '08:15', 'CANCELLED')
    verify('approved', ['discover','delay','handover','query','finish'], '08:17', 'ACTIVE')
    print('6/6 live TCP dashboard scenarios passed')
