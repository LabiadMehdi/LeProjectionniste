# Installer le bot sur un serveur (VPS Ubuntu 24.04)

Remplace `IP_DU_SERVEUR` par l'adresse IP reçue par e-mail.
Les commandes qui commencent par `[PC]` se tapent sur ton PC, les autres
sur le serveur.

## 1. Se connecter au serveur

```
[PC] ssh ubuntu@IP_DU_SERVEUR
```

Chez OVH, l'utilisateur s'appelle `ubuntu`. Le mot de passe est dans l'e-mail.
Au premier login, le serveur peut demander de choisir un nouveau mot de passe.

## 1 bis. Se connecter avec ta clé SSH plutôt qu'un mot de passe

Depuis ton PC (dans un autre terminal), envoie ta clé au serveur :

```
[PC] ssh-copy-id ubuntu@IP_DU_SERVEUR
```

Puis vérifie que `ssh ubuntu@IP_DU_SERVEUR` ne demande plus le mot de passe.
**Seulement si c'est le cas**, interdis la connexion par mot de passe :

```
echo "PasswordAuthentication no" | sudo tee /etc/ssh/sshd_config.d/00-pas-de-mot-de-passe.conf
sudo systemctl restart ssh
```

Le nom commence par `00` pour passer avant le fichier `50-cloud-init.conf`
d'OVH, qui autorise les mots de passe.

Garde le terminal déjà connecté ouvert, et vérifie dans un nouveau terminal
que `ssh ubuntu@IP_DU_SERVEUR` marche toujours avant de le fermer.

## 2. Mettre le serveur à jour et installer Python

```
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3-venv git
```

## 3. Activer le pare-feu

Il bloque tout sauf la connexion SSH (le bot n'a besoin d'aucun port ouvert).

```
sudo ufw allow OpenSSH
sudo ufw enable
```

## 4. Créer un utilisateur dédié au bot

Le bot tourne avec son propre compte, sans droits d'administrateur.

```
sudo adduser --disabled-password --gecos "" bot
```

## 5. Récupérer le code et installer les dépendances

```
sudo -iu bot
git clone https://github.com/LabiadMehdi/LeProjectionniste.git
cd LeProjectionniste
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
exit
```

Si le dépôt GitHub est privé, `git clone` demandera un identifiant : utilise
ton nom d'utilisateur GitHub et un « personal access token » comme mot de passe.

## 6. Copier les clés et la base depuis ton PC

**Arrête d'abord le bot sur ton PC** (Ctrl+C) : deux bots lancés en même
temps répondraient en double.

Le `.env` contient les clés secrètes, il n'est pas sur GitHub.
`trailers.db` garde les trailers déjà postés et les titres suivis.

```
[PC] cd ~/perso/LeProjectionniste
[PC] scp .env trailers.db ubuntu@IP_DU_SERVEUR:/tmp/
```

Puis sur le serveur :

```
sudo mv /tmp/.env /tmp/trailers.db /home/bot/LeProjectionniste/
sudo chown bot:bot /home/bot/LeProjectionniste/.env /home/bot/LeProjectionniste/trailers.db
sudo chmod 600 /home/bot/LeProjectionniste/.env
```

## 7. Lancer le bot comme un service

```
sudo cp /home/bot/LeProjectionniste/deploy/leprojectionniste.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now leprojectionniste
```

Le bot démarre, et redémarrera tout seul s'il plante ou si le serveur redémarre.

## Au quotidien

Voir si le bot tourne :
```
sudo systemctl status leprojectionniste
```

Voir ses messages en direct (Ctrl+C pour quitter) :
```
sudo journalctl -u leprojectionniste -f
```

Mettre à jour le bot après un `git push` depuis ton PC :
```
sudo -iu bot bash -c "cd LeProjectionniste && git pull && .venv/bin/pip install -r requirements.txt"
sudo systemctl restart leprojectionniste
```

Changer une valeur du `.env` (par exemple le salon des trailers) :
```
sudo nano /home/bot/LeProjectionniste/.env
sudo systemctl restart leprojectionniste
```
