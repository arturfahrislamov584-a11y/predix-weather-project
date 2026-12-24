# Скрипт публикации сайта на GitHub Pages.
# Требуется один раз выполнить `gh auth login` (интерактивно, в вашем браузере).
# Использование:  powershell -ExecutionPolicy Bypass -File scripts\deploy_github_pages.ps1 [-Repo predix-weather]
# Повторный запуск: коммитит изменённый site/index.html и пушит в main; Pages включаются только если ещё не включены.
# Git-каталог Pages-репозитория лежит в <корень>\.pages-git (вне site/, чтобы site/ отслеживался в основном репо).
param([string]$Repo = 'predix-weather')

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$site = Join-Path $root 'site'
$gitDir = Join-Path $root '.pages-git'
if (-not (Test-Path (Join-Path $site 'index.html'))) {
    throw 'site/index.html не найден: сначала выполните  .venv\Scripts\python.exe scripts\build_site.py'
}

gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
    throw 'gh не авторизован. Выполните один раз:  gh auth login  (или задайте GH_TOKEN), затем повторите скрипт.'
}

# Совместимость со старым расположением: .git внутри site/.
if ((-not (Test-Path $gitDir)) -and (Test-Path (Join-Path $site '.git'))) {
    Move-Item -LiteralPath (Join-Path $site '.git') -Destination $gitDir
}
if (-not (Test-Path $gitDir)) {
    & git "--git-dir=$gitDir" "--work-tree=$site" init -b main | Out-Null
}

$login = (gh api user --jq .login).Trim()
$full = "$login/$Repo"

Push-Location $site
try {
    & git "--git-dir=$gitDir" "--work-tree=$site" config user.name $login
    & git "--git-dir=$gitDir" "--work-tree=$site" config user.email "$login@users.noreply.github.com"

    $files = @("index.html", ".nojekyll")
    if (Test-Path (Join-Path $site "investors.html")) { $files += "investors.html" }
    if (Test-Path (Join-Path $site "manhattan.html")) { $files += "manhattan.html" }
    if (Test-Path (Join-Path $site "predix.html")) { $files += "predix.html" }
    & git "--git-dir=$gitDir" "--work-tree=$site" add @files
    $dirty = & git "--git-dir=$gitDir" "--work-tree=$site" status --porcelain
    if ($dirty) {
        & git "--git-dir=$gitDir" "--work-tree=$site" commit -m "Predix Weather research site: update $(Get-Date -Format 'yyyy-MM-dd HH:mm')" | Out-Null
    }

    $exists = $false
    try {
        gh repo view $full --json name 2>$null | Out-Null
        $exists = ($LASTEXITCODE -eq 0)
    } catch { $exists = $false }
    if (-not $exists) {
        gh repo create $full --public | Out-Null
    }
    $remotes = @(& git "--git-dir=$gitDir" remote)
    if (-not ($remotes -contains 'origin')) {
        & git "--git-dir=$gitDir" remote add origin "https://github.com/$full.git"
    }
    & git "--git-dir=$gitDir" push -u origin main

    # GitHub Pages включаем, только если они ещё не включены (повторный POST вернул бы 409).
    $pagesEnabled = $false
    try {
        gh api "repos/$full/pages" 2>$null | Out-Null
        $pagesEnabled = ($LASTEXITCODE -eq 0)
    } catch { $pagesEnabled = $false }
    if (-not $pagesEnabled) {
        try {
            '{"source":{"branch":"main","path":"/"}}' | Set-Content -Path pages.json -Encoding ascii
            gh api --input pages.json "repos/$full/pages" | Out-Null
        } catch {
            Write-Output "Pages: включение вернуло ошибку (возможно, уже включены): $($_.Exception.Message)"
        } finally {
            Remove-Item pages.json -ErrorAction SilentlyContinue
        }
    }

    Write-Output "Готово. Сайт: https://$login.github.io/$Repo/  (Pages обновляется 1-2 минуты после push)"
} finally {
    Pop-Location
}
