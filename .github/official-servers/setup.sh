# Creates the files and the git repository the official-servers configs point at. Usage: setup.sh WORKDIR
set -e
W="$1"
mkdir -p "$W/fs/notes" "$W/fs/empty" "$W/repo"
echo "hello" > "$W/fs/README.md"
echo "a" > "$W/fs/notes/a.txt"
echo "old text" > "$W/fs/edit.txt"
echo "x" > "$W/fs/move-me.txt"
echo "x" > "$W/fs/delete-me.txt"
: > "$W/fs/log.txt"
printf '\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\1\0\0\0\1\x08\x06\0\0\0\x1f\x15\xc4\x89\0\0\0\rIDATx\x9cc\xf8\x0f\0\0\x01\x01\0\x05\x18\xd8N\0\0\0\0IEND\xaeB`\x82' > "$W/fs/pixel.png"
git -C "$W/repo" init -q -b main
echo "hello" > "$W/repo/README.md"
git -C "$W/repo" add README.md
git -C "$W/repo" -c user.name=ci -c user.email=ci@example.com commit -qm init
git -C "$W/repo" branch side
git -C "$W/repo" config user.name ci && git -C "$W/repo" config user.email ci@example.com
