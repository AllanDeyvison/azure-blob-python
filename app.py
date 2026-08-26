import io
import os
from pathlib import Path
from datetime import datetime, timezone
import uuid

from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.data.tables import TableServiceClient
from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename


load_dotenv(Path(__file__).with_name(".env"))

CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
CONTAINER_NAME = os.getenv("AZURE_STORAGE_CONTAINER", "imagens")

BLOB_LOG_TABLE = "BlobLogs"
ACCESS_LOG_TABLE = "AccessLogs"
ACCESS_LOG_BY_DAY_TABLE = "AccessLogsByDay"
MAX_INVERTED_TIMESTAMP = 9999999999999999

if not CONNECTION_STRING:
    raise RuntimeError("AZURE_STORAGE_CONNECTION_STRING não foi configurada.")

blob_service_client = BlobServiceClient.from_connection_string(
    CONNECTION_STRING,
    connection_timeout=5,
    read_timeout=5,
    retry_total=1,
)
container_client = blob_service_client.get_container_client(CONTAINER_NAME)
table_service_client = TableServiceClient.from_connection_string(
    CONNECTION_STRING,
    connection_timeout=5,
    read_timeout=5,
    retry_total=1,
)
blob_log_table = table_service_client.get_table_client(BLOB_LOG_TABLE)
access_log_table = table_service_client.get_table_client(ACCESS_LOG_TABLE)
access_log_by_day_table = table_service_client.get_table_client(ACCESS_LOG_BY_DAY_TABLE)

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "chave-local-desenvolvimento")

def criar_recursos_azure():
    try:
        if not container_client.exists():
            container_client.create_container()
    except AzureError:
        pass

    try:
        table_service_client.create_table_if_not_exists(BLOB_LOG_TABLE)
    except AzureError:
        pass

    try:
        table_service_client.create_table_if_not_exists(ACCESS_LOG_TABLE)
    except AzureError:
        pass

    try:
        table_service_client.create_table_if_not_exists(ACCESS_LOG_BY_DAY_TABLE)
    except AzureError:
        pass

# def criar_container():
#     try:
#         container_client.create_container()
#     except AzureError:
#         pass


@app.get("/")
def index():
    id_usuario_consulta = (request.args.get("id_usuario") or "").strip()
    mostrar_hoje = request.args.get("mostrar_hoje") == "1"
    acesso_liberado = bool(session.get("acesso"))
    acessos_usuario = []
    acessos_hoje = []

    arquivos = []
    if acesso_liberado:
        try:
            arquivos = list(container_client.list_blobs())
        except AzureError as erro:
            flash(f"Não foi possível listar os arquivos: {erro}", "error")
            arquivos = []

    if id_usuario_consulta:
        try:
            acessos_usuario = consultar_acessos_usuario(id_usuario_consulta)
        except AzureError:
            flash("Nao foi possivel consultar os logs de acesso.", "error")

    if mostrar_hoje:
        try:
            acessos_hoje = consultar_entradas_por_data(datetime.now(timezone.utc).date().isoformat())
        except AzureError:
            flash("Nao foi possivel consultar quem entrou hoje.", "error")

    return render_template(
        "index.html",
        arquivos=arquivos,
        container=CONTAINER_NAME,
        id_usuario_consulta=id_usuario_consulta,
        acessos_usuario=acessos_usuario,
        mostrar_hoje=mostrar_hoje,
        acessos_hoje=acessos_hoje,
        acesso_liberado=acesso_liberado,
    )


def exigir_acesso():
    if session.get("acesso"):
        return None

    mensagem = "Registre uma ENTRADA antes de acessar os arquivos."
    if request.accept_mimetypes.accept_html or not request.is_json:
        flash(mensagem, "error")
        return redirect(url_for("index"))
    return jsonify({"erro": mensagem}), 403


@app.post("/upload")
def upload():
    bloqueio = exigir_acesso()
    if bloqueio:
        return bloqueio

    arquivo = request.files.get("arquivo")

    if not arquivo or not arquivo.filename:
        flash("Escolha uma imagem antes de enviar.", "error")
        return redirect(url_for("index"))

    nome_blob = secure_filename(arquivo.filename)
    if not nome_blob:
        flash("O nome do arquivo não é válido.", "error")
        return redirect(url_for("index"))

    try:
        container_client.upload_blob(
            name=nome_blob,
            data=arquivo.stream,
            overwrite=True,
            content_settings=ContentSettings(
                content_type=arquivo.content_type or "application/octet-stream"
            )
        )

        log_criado = registrar_log_upload(
            nome_blob=nome_blob,
            tipo_arquivo=arquivo.content_type or "application/octet-stream",
            tamanho=arquivo.content_length or 0,
            usuario="Usuario01"
        )

        flash(f"'{nome_blob}' enviado com sucesso.", "success")
        if not log_criado:
            flash("O arquivo foi enviado, mas nao foi possivel gravar o log no Table Storage.", "error")
        # container_client.upload_blob(
        #     name=nome_blob,
        #     data=arquivo.stream,
        #     overwrite=True,
        #     content_settings=ContentSettings(
        #         content_type=arquivo.content_type or "application/octet-stream"
        #     )
        # )
        # flash(f"'{nome_blob}' enviado com sucesso.", "success")
    except AzureError as erro:
        flash(f"Erro ao enviar o arquivo: {erro}", "error")

    return redirect(url_for("index"))

def registrar_log_upload(
    nome_blob,
    tipo_arquivo,
    tamanho,
    usuario="Usuario01"
):
    agora = datetime.now(timezone.utc)

    entidade = {
        "PartitionKey": "BlobUpload",
        "RowKey": f"{agora.strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4()}",
        "FileName": nome_blob,
        "FileType": tipo_arquivo,
        "FileSize": tamanho,
        "BlobName": nome_blob,
        "Action": "UPLOAD",
        "UserId": usuario,
        "DateTime": agora.isoformat(),
    }

    try:
        blob_log_table.create_entity(entity=entidade)
        return True
    except AzureError:
        return False


def gerar_inverted_timestamp(data_hora):
    timestamp_microsegundos = int(data_hora.timestamp() * 1_000_000)
    return f"{MAX_INVERTED_TIMESTAMP - timestamp_microsegundos:016d}"


def consultar_acessos_usuario(id_usuario):
    return list(access_log_table.query_entities(
        query_filter="PartitionKey eq @id_usuario",
        parameters={"id_usuario": id_usuario}
    ))


def consultar_entradas_por_data(data_consulta):
    return list(access_log_by_day_table.query_entities(
        query_filter="PartitionKey eq @data_consulta and TipoAcesso eq @tipo_acesso",
        parameters={
            "data_consulta": data_consulta,
            "tipo_acesso": "ENTRADA",
        }
    ))


def registrar_acesso(id_usuario, id_local, tipo_acesso):
    agora = datetime.now(timezone.utc)
    inverted_timestamp = gerar_inverted_timestamp(agora)

    entidade_principal = {
        "PartitionKey": id_usuario,
        "RowKey": f"{inverted_timestamp}_{id_local}",
        "IdUsuario": id_usuario,
        "IdLocal": id_local,
        "TipoAcesso": tipo_acesso,
        "DataHora": agora.isoformat(),
    }

    # AccessLogs otimiza "onde o usuario esteve?" por PartitionKey = IdUsuario.
    # O timestamp em microssegundos reduz o risco de colisao sem descaracterizar o RowKey.
    access_log_table.create_entity(entity=entidade_principal)

    # AccessLogsByDay evita Table Scan para "quem entrou hoje?", agrupando por data.
    entidade_por_dia = {
        "PartitionKey": agora.date().isoformat(),
        "RowKey": f"{inverted_timestamp}_{id_usuario}",
        "IdUsuario": id_usuario,
        "IdLocal": id_local,
        "TipoAcesso": tipo_acesso,
        "DataHora": agora.isoformat(),
    }
    access_log_by_day_table.create_entity(entity=entidade_por_dia)

    return entidade_principal


@app.post("/acesso")
def criar_acesso():
    json_request = request.is_json
    dados = request.get_json(silent=True) if json_request else request.form
    id_usuario = (dados.get("id_usuario") or "").strip()
    id_local = (dados.get("id_local") or "").strip()
    tipo_acesso = (dados.get("tipo_acesso") or "").strip().upper()

    if not id_usuario or not id_local or not tipo_acesso:
        mensagem = "Informe ID do usuario, ID do local e tipo de acesso."
        if json_request:
            return jsonify({"erro": mensagem}), 400
        flash(mensagem, "error")
        return redirect(url_for("index", id_usuario=id_usuario))

    if tipo_acesso not in {"ENTRADA", "SAIDA"}:
        mensagem = "Tipo de acesso invalido. Use ENTRADA ou SAIDA."
        if json_request:
            return jsonify({"erro": mensagem}), 400
        flash(mensagem, "error")
        return redirect(url_for("index", id_usuario=id_usuario))

    try:
        entidade = registrar_acesso(id_usuario, id_local, tipo_acesso)
    except AzureError:
        mensagem = "Erro ao registrar acesso."
        if json_request:
            return jsonify({"erro": mensagem}), 503
        flash(mensagem, "error")
        return redirect(url_for("index", id_usuario=id_usuario))

    if not json_request:
        if tipo_acesso == "ENTRADA":
            session["acesso"] = {
                "id_usuario": id_usuario,
                "id_local": id_local,
            }
        else:
            session.pop("acesso", None)
        flash("Acesso registrado com sucesso.", "success")
        return redirect(url_for("index", id_usuario=id_usuario, mostrar_hoje="1"))

    if tipo_acesso == "ENTRADA":
        session["acesso"] = {
            "id_usuario": id_usuario,
            "id_local": id_local,
        }
    else:
        session.pop("acesso", None)

    return jsonify({
        "mensagem": "Acesso registrado com sucesso.",
        "acesso": dict(entidade),
    }), 201


@app.get("/acessos/<id_usuario>")
def listar_acessos_usuario(id_usuario):
    try:
        acessos = consultar_acessos_usuario(id_usuario)
    except AzureError:
        return jsonify({
            "erro": "Nao foi possivel consultar os acessos no Table Storage."
        }), 503

    return jsonify({
        "usuario": id_usuario,
        "quantidade_acessos": len(acessos),
        "acessos": [dict(acesso) for acesso in acessos],
    })


@app.get("/acessos-hoje")
def listar_acessos_hoje():
    data_consulta = request.args.get("data") or datetime.now(timezone.utc).date().isoformat()

    try:
        acessos = consultar_entradas_por_data(data_consulta)
    except AzureError:
        if request.accept_mimetypes.accept_html:
            flash("Nao foi possivel consultar quem entrou hoje.", "error")
            return redirect(url_for("index"))
        return jsonify({
            "erro": "Nao foi possivel consultar os acessos do dia no Table Storage."
        }), 503

    if request.accept_mimetypes.accept_html:
        acesso_liberado = bool(session.get("acesso"))
        arquivos = []
        if acesso_liberado:
            try:
                arquivos = list(container_client.list_blobs())
            except AzureError as erro:
                flash(f"NÃ£o foi possÃ­vel listar os arquivos: {erro}", "error")
                arquivos = []

        return render_template(
            "index.html",
            arquivos=arquivos,
            container=CONTAINER_NAME,
            id_usuario_consulta="",
            acessos_usuario=[],
            mostrar_hoje=True,
            acessos_hoje=acessos,
            acesso_liberado=acesso_liberado,
        )

    return jsonify({
        "data": data_consulta,
        "quantidade": len(acessos),
        "acessos": [dict(acesso) for acesso in acessos],
    })


@app.get("/download/<path:nome_blob>")
def download(nome_blob):
    bloqueio = exigir_acesso()
    if bloqueio:
        return bloqueio

    try:
        dados = container_client.get_blob_client(nome_blob).download_blob().readall()
        return send_file(
            io.BytesIO(dados),
            as_attachment=True,
            download_name=Path(nome_blob).name
        )
    except ResourceNotFoundError:
        flash("Arquivo não encontrado.", "error")
        return redirect(url_for("index"))
    except AzureError as erro:
        flash(f"Erro ao baixar o arquivo: {erro}", "error")
        return redirect(url_for("index"))


if __name__ == "__main__":
    criar_recursos_azure()
    print(f"Aplicação disponível em http://127.0.0.1:5000 (container: {CONTAINER_NAME})")
    app.run(debug=True)
