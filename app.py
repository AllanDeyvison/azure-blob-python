import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceExistsError, AzureError


# ============================================================
# CONFIGURAÇÃO
# ============================================================

load_dotenv()

CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
CONTAINER_NAME = os.getenv("AZURE_STORAGE_CONTAINER", "imagens")


# ============================================================
# VALIDAÇÃO DAS VARIÁVEIS DE AMBIENTE
# ============================================================

if not CONNECTION_STRING:
    print(
        "ERRO: A variável AZURE_STORAGE_CONNECTION_STRING "
        "não foi configurada."
    )
    sys.exit(1)


# ============================================================
# CONEXÃO COM O AZURE BLOB STORAGE
# ============================================================

try:
    blob_service_client = BlobServiceClient.from_connection_string(
        CONNECTION_STRING
    )

    container_client = blob_service_client.get_container_client(
        CONTAINER_NAME
    )

    print("Conexão com Azure Blob Storage realizada com sucesso.")

except AzureError as e:
    print(f"Erro ao conectar ao Azure: {e}")
    sys.exit(1)


# ============================================================
# CRIAR CONTAINER CASO NÃO EXISTA
# ============================================================

def criar_container():
    try:
        container_client.create_container()
        print(f"Container '{CONTAINER_NAME}' criado com sucesso.")

    except ResourceExistsError:
        print(f"Container '{CONTAINER_NAME}' já existe.")

    except AzureError as e:
        print(f"Erro ao criar container: {e}")


# ============================================================
# UPLOAD DE ARQUIVO
# ============================================================

def upload_arquivo(caminho_arquivo):
    caminho = Path(caminho_arquivo)

    if not caminho.exists():
        print(f"Arquivo não encontrado: {caminho}")
        return

    if not caminho.is_file():
        print(f"O caminho informado não é um arquivo: {caminho}")
        return

    nome_blob = caminho.name

    try:
        blob_client = container_client.get_blob_client(
            blob=nome_blob
        )

        with open(caminho, "rb") as arquivo:
            blob_client.upload_blob(
                arquivo,
                overwrite=True
            )

        print("\nUpload realizado com sucesso!")
        print(f"Arquivo local: {caminho}")
        print(f"Blob: {nome_blob}")

    except AzureError as e:
        print(f"Erro durante o upload: {e}")


# ============================================================
# LISTAR BLOBS
# ============================================================

def listar_arquivos():
    print("\nArquivos armazenados no container:")
    print("-" * 50)

    try:
        blobs = container_client.list_blobs()

        encontrou = False

        for blob in blobs:
            encontrou = True
            print(f"- {blob.name}")
            print(f"  Tamanho: {blob.size} bytes")

        if not encontrou:
            print("Nenhum arquivo encontrado.")

    except AzureError as e:
        print(f"Erro ao listar arquivos: {e}")


# ============================================================
# DOWNLOAD DE ARQUIVO
# ============================================================

def download_arquivo(nome_blob, caminho_destino):
    try:
        blob_client = container_client.get_blob_client(
            blob=nome_blob
        )

        caminho_destino = Path(caminho_destino)

        # Cria a pasta de destino caso ela não exista
        caminho_destino.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        with open(caminho_destino, "wb") as arquivo:
            dados = blob_client.download_blob()

            arquivo.write(dados.readall())

        print("\nDownload realizado com sucesso!")
        print(f"Blob: {nome_blob}")
        print(f"Arquivo salvo em: {caminho_destino}")

    except AzureError as e:
        print(f"Erro durante o download: {e}")


# ============================================================
# MENU
# ============================================================

def menu():
    while True:
        print("\n")
        print("=" * 50)
        print("     AZURE BLOB STORAGE - PYTHON")
        print("=" * 50)
        print("1 - Fazer upload de imagem")
        print("2 - Listar arquivos")
        print("3 - Fazer download")
        print("4 - Sair")
        print("=" * 50)

        opcao = input("Escolha uma opção: ")

        if opcao == "1":

            caminho = input(
                "Digite o caminho da imagem local: "
            )

            upload_arquivo(caminho)

        elif opcao == "2":

            listar_arquivos()

        elif opcao == "3":

            nome_blob = input(
                "Digite o nome do arquivo no Azure: "
            )

            caminho_destino = input(
                "Digite onde deseja salvar o arquivo: "
            )

            download_arquivo(
                nome_blob,
                caminho_destino
            )

        elif opcao == "4":

            print("Programa encerrado.")
            break

        else:

            print("Opção inválida.")


# ============================================================
# EXECUÇÃO
# ============================================================

if __name__ == "__main__":

    criar_container()

    menu()