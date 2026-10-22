# check_stage1.ps1 — минимальная проверка этапа 1 по ТЗ
# Запуск: .\check_stage1.ps1
# Опционально: .\check_stage1.ps1 -BaseUrl "http://127.0.0.1:18000"

param(
    [string]$BaseUrl = "http://127.0.0.1:18000"
)

$ErrorActionPreference = "Stop"
$script:passed = 0
$script:failed = 0
$script:failures = @()

function Invoke-Api {
    param(
        [string]$Method = "GET",
        [string]$Path,
        [object]$Body = $null,
        [switch]$AllowError
    )
    $uri = "$BaseUrl$Path"
    $params = @{ Method = $Method; Uri = $uri; TimeoutSec = 15 }
    if ($null -ne $Body) {
        $params.ContentType = "application/json"
        $params.Body = ($Body | ConvertTo-Json -Depth 5)
    }
    try {
        $resp = Invoke-WebRequest @params -UseBasicParsing
        return @{ Status = [int]$resp.StatusCode; Content = $resp.Content }
    } catch {
        $code = $null
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        if ($AllowError) {
            return @{ Status = $code; Content = $null }
        }
        throw
    }
}

function Check {
    param([string]$Name, [scriptblock]$Test)
    try {
        $ok = & $Test
        if ($ok) {
            Write-Host "PASS  $Name" -ForegroundColor Green
            $script:passed++
        } else {
            Write-Host "FAIL  $Name" -ForegroundColor Red
            $script:failed++
            $script:failures += $Name
        }
    } catch {
        Write-Host "FAIL  $Name  ($($_.Exception.Message))" -ForegroundColor Red
        $script:failed++
        $script:failures += $Name
    }
}

Write-Host "=== Stage 1 checklist: $BaseUrl ===" -ForegroundColor Cyan


Check "API отвечает (GET /users)" {
    $r = Invoke-Api -Path "/users?limit=1"
    $r.Status -eq 200
}

$uid = (Invoke-Api -Path "/users?limit=1").Content | ConvertFrom-Json | Select-Object -ExpandProperty items | Select-Object -First 1 -ExpandProperty user_id
$iid = (Invoke-Api -Path "/items?limit=100").Content | ConvertFrom-Json | Select-Object -ExpandProperty items | Where-Object { $_.is_available } | Select-Object -First 1 -ExpandProperty item_id
Write-Host "  using uid=$uid iid=$iid"


$newUser = $null
Check "POST /users -> 201 + user_id/created_at" {
    $r = Invoke-Api -Method Post -Path "/users"
    $obj = $r.Content | ConvertFrom-Json
    $script:newUser = $obj
    $r.Status -eq 201 -and $obj.user_id -and $obj.created_at
}

Check "GET /users/{id} -> 200" {
    $r = Invoke-Api -Path "/users/$($script:newUser.user_id)"
    $r.Status -eq 200
}

Check "GET /users list shape {items,limit,offset}" {
    $r = Invoke-Api -Path "/users?limit=2&offset=0"
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 200 -and $obj.items -and $obj.limit -eq 2 -and $obj.offset -eq 0
}

Check "GET /users/nope -> 404" {
    $r = Invoke-Api -Path "/users/nope" -AllowError
    $r.Status -eq 404
}

Check "DELETE /users/{id} -> 204" {
    $r = Invoke-Api -Method Delete -Path "/users/$($script:newUser.user_id)"
    $r.Status -eq 204
}

Check "DELETE /users/{id} повторно -> 404" {
    $r = Invoke-Api -Method Delete -Path "/users/$($script:newUser.user_id)" -AllowError
    $r.Status -eq 404
}

Check "GET /users?limit=0 -> 422" {
    $r = Invoke-Api -Path "/users?limit=0" -AllowError
    $r.Status -eq 422
}

Check "GET /users?offset=-1 -> 422" {
    $r = Invoke-Api -Path "/users?offset=-1" -AllowError
    $r.Status -eq 422
}

$newItem = $null
Check "POST /items title trim -> 201" {
    $r = Invoke-Api -Method Post -Path "/items" -Body @{ title = "  Check item  " }
    $obj = $r.Content | ConvertFrom-Json
    $script:newItem = $obj
    $r.Status -eq 201 -and $obj.title -eq "Check item" -and $obj.is_available -eq $true
}

Check "POST /items пустой title -> 422" {
    $r = Invoke-Api -Method Post -Path "/items" -Body @{ title = "   " } -AllowError
    $r.Status -eq 422
}

Check "POST /items title>256 -> 422" {
    $r = Invoke-Api -Method Post -Path "/items" -Body @{ title = ("x" * 257) } -AllowError
    $r.Status -eq 422
}

Check "GET /items/{id} -> 200" {
    $r = Invoke-Api -Path "/items/$($script:newItem.item_id)"
    $r.Status -eq 200
}

Check "PATCH is_available=false -> 200" {
    $r = Invoke-Api -Method Patch -Path "/items/$($script:newItem.item_id)" -Body @{ is_available = $false }
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 200 -and $obj.is_available -eq $false
}

Check "GET /items включает недоступный" {
    $r = Invoke-Api -Path "/items?limit=100"
    $ids = ($r.Content | ConvertFrom-Json).items.item_id
    $ids -contains $script:newItem.item_id
}

Check "PATCH пустой {} -> 422" {
    $r = Invoke-Api -Method Patch -Path "/items/$($script:newItem.item_id)" -Body @{} -AllowError
    $r.Status -eq 422
}

Check "PATCH null -> 422" {
    $r = Invoke-Api -Method Patch -Path "/items/$($script:newItem.item_id)" -Body @{ title = $null } -AllowError
    $r.Status -eq 422
}

Check "DELETE /items/{id} -> 204" {
    $r = Invoke-Api -Method Delete -Path "/items/$($script:newItem.item_id)"
    $r.Status -eq 204
}

Check "PATCH удалённого -> 404" {
    $r = Invoke-Api -Method Patch -Path "/items/$($script:newItem.item_id)" -Body @{ is_available = $true } -AllowError
    $r.Status -eq 404
}

Check "DELETE /items/{id} повторно -> 404" {
    $r = Invoke-Api -Method Delete -Path "/items/$($script:newItem.item_id)" -AllowError
    $r.Status -eq 404
}

Check "GET /items не содержит удалённый" {
    $r = Invoke-Api -Path "/items?limit=100"
    $ids = ($r.Content | ConvertFrom-Json).items.item_id
    -not ($ids -contains $script:newItem.item_id)
}

$ev = $null
Check "POST /events новое -> 201 accepted" {
    $script:ev = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = $uid
        item_id  = $iid
        rating   = 5
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $script:ev
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 201 -and $obj.status -eq "accepted"
}

Check "POST /events повтор -> 200 duplicate" {
    $r = Invoke-Api -Method Post -Path "/events" -Body $script:ev
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 200 -and $obj.status -eq "duplicate"
}

Check "POST /events тот же UUID, другой rating -> 409" {
    $bad = @{
        event_id = $script:ev.event_id
        user_id  = $uid
        item_id  = $iid
        rating   = 4
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    $r.Status -eq 409
}

Check "POST /events неизвестный юзер -> 404" {
    $bad = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = "nope"
        item_id  = $iid
        rating   = 5
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    $r.Status -eq 404
}

Check "POST /events неизвестный айтем -> 404" {
    $bad = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = $uid
        item_id  = "nope"
        rating   = 5
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    $r.Status -eq 404
}

Check "POST /events rating=0 -> 422" {
    $bad = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = $uid
        item_id  = $iid
        rating   = 0
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    $r.Status -eq 422
}

Check "POST /events невалидный UUID -> 422" {
    $bad = @{
        event_id = "not-a-uuid"
        user_id  = $uid
        item_id  = $iid
        rating   = 5
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    $r.Status -eq 422
}

Check "POST /events недоступный айтем -> 404" {
    $tmp = (Invoke-Api -Method Post -Path "/items" -Body @{ title = "Unavailable item" }).Content | ConvertFrom-Json
    Invoke-Api -Method Patch -Path "/items/$($tmp.item_id)" -Body @{ is_available = $false } | Out-Null
    $bad = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = $uid
        item_id  = $tmp.item_id
        rating   = 5
    }
    $r = Invoke-Api -Method Post -Path "/events" -Body $bad -AllowError
    Invoke-Api -Method Delete -Path "/items/$($tmp.item_id)" | Out-Null
    $r.Status -eq 404
}

Check "POST /events duplicate после удаления юзера -> 200 duplicate" {
    $tmpUser = (Invoke-Api -Method Post -Path "/users").Content | ConvertFrom-Json
    $ev2 = @{
        event_id = [guid]::NewGuid().ToString()
        user_id  = $tmpUser.user_id
        item_id  = $iid
        rating   = 3
    }
    Invoke-Api -Method Post -Path "/events" -Body $ev2 | Out-Null
    Invoke-Api -Method Delete -Path "/users/$($tmpUser.user_id)" | Out-Null
    $r = Invoke-Api -Method Post -Path "/events" -Body $ev2
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 200 -and $obj.status -eq "duplicate"
}


Check "GET /recommendations -> 200 (default/personal)" {
    $r = Invoke-Api -Path "/recommendations?user_id=$uid&k=5"
    $obj = $r.Content | ConvertFrom-Json
    $r.Status -eq 200 -and ($obj.source -in @("default", "personal"))
}

Check "GET /recommendations неизвестный юзер -> 404" {
    $r = Invoke-Api -Path "/recommendations?user_id=nope&k=5" -AllowError
    $r.Status -eq 404
}

Check "GET /recommendations k=0 -> 422" {
    $r = Invoke-Api -Path "/recommendations?user_id=$uid&k=0" -AllowError
    $r.Status -eq 422
}

Check "GET /recommendations k=51 -> 422" {
    $r = Invoke-Api -Path "/recommendations?user_id=$uid&k=51" -AllowError
    $r.Status -eq 422
}


Write-Host ""
Write-Host "result: $($script:passed) passed, $($script:failed) failed" -ForegroundColor Cyan
if ($script:failed -gt 0) {
    Write-Host "Failures:" -ForegroundColor Red
    $script:failures | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    exit 1
} else {
    Write-Host "Stage 1 checklist: ALL PASS" -ForegroundColor Green
    exit 0
}