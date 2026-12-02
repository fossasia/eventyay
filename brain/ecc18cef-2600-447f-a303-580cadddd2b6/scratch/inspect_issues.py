import urllib.request
import json

issue_numbers = [7704, 7702, 7701, 7700, 7699, 7675, 7674, 7655]

for num in issue_numbers:
    url = f'https://api.github.com/repos/fossasia/eventyay/issues/{num}'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode())
            print(f"=== #{num}: {data['title']} ===")
            print(f"State: {data['state']}, Comments: {data['comments']}")
            print(f"Assignees: {[a['login'] for a in data.get('assignees', [])]}")
            body = data.get('body', '') or ''
            print("Body snippet:\n" + body[:400] + ("..." if len(body) > 400 else ""))
            print("\n")
    except Exception as e:
        print(f"Error #{num}:", e)
