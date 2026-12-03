import urllib.request, json, os

K = 'sk-fish-UiLMSzkKLWCfJbKJUWDThRNqkMJvMrZTdqulXjMgpla08LVuw'
out = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script\samples\fish'
os.makedirs(out, exist_ok=True)
text = ('నమస్కారం. Health insurance card మీ wallet లో ఉంటే, hospital లో emergency వచ్చినప్పుడు... '
        'ఒక్క రూపాయి కూడా కట్టాల్సిన అవసరం లేదు అని మీరు నమ్ముతున్నారా? '
        'నిజానికి, ఈ రోజు మన దేశంలో జరుగుతున్న reality ఏంటంటే... '
        'insurance company ల దగ్గర చాలా claims reject అవుతున్నాయి.')
voices = {
    'male_MaleTelugu': '3fa40f9596bb4f0c8cd1d796eac43fa5',
    'male_Karthik': '3c4f38ade425426192794d5731bbef36',
    'male_Venky': '2d3cced47ef44345b62e3b4224b9ad12',
    'male_Simha': 'bbc34b06f7c841dfad18a15199dff84b',
    'female_TeluguFemale1': '735a2e696d1d4131902f519a2759b31b',
    'female_Sravani': '37eadcf844804e9b83d7fc931368114e',
    'female_Amma': '8248a0215aa341e9978e37f0565b6eac',
    'female_Prakatana': 'd5fddc382ee94bb1ada92a77beb626b6',
}
for name, rid in voices.items():
    body = {'text': text, 'reference_id': rid, 'format': 'mp3', 'latency': 'normal'}
    req = urllib.request.Request('https://api.fish.audio/v1/tts', json.dumps(body).encode(),
                                 {'Authorization': 'Bearer ' + K, 'Content-Type': 'application/json',
                                  'model': 's2.1-pro-free'})
    try:
        a = urllib.request.urlopen(req).read()
        open(os.path.join(out, f'fish_{name}.mp3'), 'wb').write(a)
        print('OK', name, len(a), flush=True)
    except urllib.error.HTTPError as e:
        print('ERR', name, e.code, e.read().decode()[:200], flush=True)
