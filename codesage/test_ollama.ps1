$body = @{
    model    = "llama3.1:8b"
    messages = @(
        @{ role = "user"; content = "search_codebase ile embedding hesaplamasinin nerede yapildigini bul, sonra o fonksiyonu oku ve nasil calistigini acikla" }
    )
    tools    = @(
        @{ type = "function"; function = @{ name = "read_file"; description = "Read the full contents of a file, given a path relative to the repo root."; parameters = @{ type = "object"; properties = @{ path = @{ type = "string" } }; required = @("path") } } },
        @{ type = "function"; function = @{ name = "write_file"; description = "Overwrite a file with new content."; parameters = @{ type = "object"; properties = @{ path = @{ type = "string" }; content = @{ type = "string" } }; required = @("path", "content") } } },
        @{ type = "function"; function = @{ name = "run_shell"; description = "Run a shell command inside the repo root."; parameters = @{ type = "object"; properties = @{ command = @{ type = "string" } }; required = @("command") } } },
        @{ type = "function"; function = @{ name = "search_codebase"; description = "Semantic search over the indexed codebase."; parameters = @{ type = "object"; properties = @{ query = @{ type = "string" }; top_k = @{ type = "integer" } }; required = @("query") } } }
    )
    stream   = $false
} | ConvertTo-Json -Depth 10

$response = Invoke-RestMethod -Uri "http://localhost:11434/api/chat" -Method Post -Body $body -ContentType "application/json"
$response | ConvertTo-Json -Depth 10