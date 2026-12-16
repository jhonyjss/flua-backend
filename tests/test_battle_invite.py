def test_invite_opens_a_public_landing_without_claiming_a_slot(client):
    response = client.get('/api/battles/invite')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    assert response.headers['referrer-policy'] == 'no-referrer'
    assert response.headers['cache-control'] == 'no-store'
    assert 'location.hash' in response.text
    assert 'flueai://batalha?convite=' in response.text
    assert '/join' not in response.text
    assert 'fetch(' not in response.text
    assert 'script src=' not in response.text
