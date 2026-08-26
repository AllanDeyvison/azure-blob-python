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


def usuario_logado():
    return session.get("usuario")


def exigir_acesso():
    if usuario_logado():
        return None

    mensagem = "Informe seu nome para continuar."
    if request.accept_mimetypes.accept_html or not request.is_json:
        flash(mensagem, "error")
        return redirect(url_for("login"))
    return jsonify({"erro": mensagem}), 401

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
    if not usuario_logado():
        return redirect(url_for("login"))

    id_usuario_consulta = (request.args.get("id_usuario") or "").strip()
    mostrar_hoje = request.args.get("mostrar_hoje") == "1"
    acessos_usuario = []
    acessos_hoje = []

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
        usuario=usuario_logado(),
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("index.html", login=True, container=CONTAINER_NAME)

    nome_usuario = (request.form.get("usuario") or "").strip()
    if not nome_usuario:
        flash("Informe seu nome para continuar.", "error")
        return render_template("index.html", login=True, container=CONTAINER_NAME), 400

    try:
        registrar_acesso(nome_usuario, "WEB", "ENTRADA")
    except AzureError:
        flash("Nao foi possivel registrar a entrada no Table Storage.", "error")
        return render_template("index.html", login=True, container=CONTAINER_NAME), 503

    session.clear()
    session["usuario"] = nome_usuario
    flash(f"Entrada registrada. Bem-vindo, {nome_usuario}.", "success")
    return redirect(url_for("index"))


@app.get("/logout")
def logout():
    nome_usuario = usuario_logado()
    if nome_usuario:
        try:
            registrar_acesso(nome_usuario, "WEB", "SAIDA")
        except AzureError:
            flash("A sessao foi encerrada, mas nao foi possivel registrar a saida.", "error")
    session.clear()
    return redirect(url_for("login"))


@app.post("/upload")
def upload():
    bloqueio = exigir_acesso()
    if bloqueio:
        return bloqueio

    arquivo = request.files.get("arquivo")

    if not arquivo or not arquivo.filename:
        flash("Escolha um arquivo antes de enviar.", "error")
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
            usuario=usuario_logado(),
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
    usuario,
    acao="UPLOAD",
):
    agora = datetime.now(timezone.utc)

    entidade = {
        "PartitionKey": "BlobUpload",
        "RowKey": f"{agora.strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4()}",
        "FileName": nome_blob,
        "FileType": tipo_arquivo,
        "FileSize": tamanho,
        "BlobName": nome_blob,
        "Action": acao,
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


@app.get("/acessos/<id_usuario>")
def listar_acessos_usuario(id_usuario):
    bloqueio = exigir_acesso()
    if bloqueio:
        return bloqueio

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
    bloqueio = exigir_acesso()
    if bloqueio:
        return bloqueio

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
            usuario=usuario_logado(),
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
        blob_client = container_client.get_blob_client(nome_blob)
        propriedades = blob_client.get_blob_properties()
        dados = blob_client.download_blob().readall()
        log_criado = registrar_log_upload(
            nome_blob=nome_blob,
            tipo_arquivo=propriedades.content_settings.content_type or "application/octet-stream",
            tamanho=propriedades.size or len(dados),
            usuario=usuario_logado(),
            acao="DOWNLOAD",
        )
        if not log_criado:
            flash("O arquivo foi baixado, mas nao foi possivel gravar o log.", "error")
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
