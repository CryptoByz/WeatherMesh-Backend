"""
WeatherMesh — Arc Testnet USDC Payment Service

Verified gözlem gelince kullanıcının cüzdanına micro USDC gönderir.
Arc Testnet üzerinde çalışır — Viem/ethers.js yerine direkt JSON-RPC.
"""

import os
import httpx
import asyncio
from eth_account import Account
from eth_account.signers.local import LocalAccount
from web3 import Web3

# Arc Testnet config
ARC_RPC_URL = "https://rpc.testnet.arc.network"
ARC_CHAIN_ID = 5042002
USDC_CONTRACT = "0x3600000000000000000000000000000000000000"

# Treasury — gözlem ödüllerini gönderen cüzdan
TREASURY_PRIVATE_KEY = os.getenv("ARC_TREASURY_PRIVATE_KEY", "")

# Ödül miktarı (testnet USDC)
REWARD_AMOUNT_USDC = 0.001  # 0.001 USDC per verified observation

# USDC ERC20 minimal ABI
USDC_ABI = [
    {
        "inputs": [
            {"name": "to", "type": "address"},
            {"name": "amount", "type": "uint256"}
        ],
        "name": "transfer",
        "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "nonpayable",
        "type": "function"
    },
    {
        "inputs": [{"name": "account", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function"
    },
    {
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "stateMutability": "view",
        "type": "function"
    }
]

def get_web3():
    return Web3(Web3.HTTPProvider(ARC_RPC_URL))

def get_treasury() -> LocalAccount | None:
    if not TREASURY_PRIVATE_KEY:
        return None
    return Account.from_key(TREASURY_PRIVATE_KEY)

async def send_usdc_reward(recipient_address: str, observation_id: int) -> dict:
    """
    Verified gözlem için kullanıcıya USDC gönder.
    Returns: {success, tx_hash, explorer_url, amount, error}
    """
    if not TREASURY_PRIVATE_KEY:
        return {"success": False, "error": "Treasury not configured"}

    if not recipient_address or not recipient_address.startswith("0x"):
        return {"success": False, "error": "Invalid recipient address"}

    try:
        w3 = get_web3()
        treasury = get_treasury()

        # USDC contract
        usdc = w3.eth.contract(
            address=Web3.to_checksum_address(USDC_CONTRACT),
            abi=USDC_ABI
        )

        # Decimals (Arc'ta USDC 18 decimal)
        decimals = usdc.functions.decimals().call()
        amount_raw = int(REWARD_AMOUNT_USDC * (10 ** decimals))

        # Treasury bakiyesini kontrol et
        balance = usdc.functions.balanceOf(treasury.address).call()
        if balance < amount_raw:
            return {
                "success": False,
                "error": f"Insufficient treasury balance: {balance / (10**decimals):.4f} USDC"
            }

        # Nonce al
        nonce = w3.eth.get_transaction_count(treasury.address)

        # Gas fiyatı
        gas_price = w3.eth.gas_price

        # Transaction oluştur
        tx = usdc.functions.transfer(
            Web3.to_checksum_address(recipient_address),
            amount_raw
        ).build_transaction({
            "chainId": ARC_CHAIN_ID,
            "gas": 100000,
            "gasPrice": gas_price,
            "nonce": nonce,
        })

        # İmzala ve gönder
        signed = treasury.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        tx_hash_hex = tx_hash.hex()

        # Receipt bekle (max 10s)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=10)

        explorer_url = f"https://testnet.arcscan.app/tx/{tx_hash_hex}"

        if receipt.status == 1:
            return {
                "success": True,
                "tx_hash": tx_hash_hex,
                "explorer_url": explorer_url,
                "amount": REWARD_AMOUNT_USDC,
                "observation_id": observation_id,
            }
        else:
            return {"success": False, "error": "Transaction reverted", "tx_hash": tx_hash_hex}

    except Exception as e:
        return {"success": False, "error": str(e)}

async def get_treasury_balance() -> float:
    """Treasury USDC bakiyesini döndür."""
    try:
        w3 = get_web3()
        treasury = get_treasury()
        if not treasury:
            return 0.0
        usdc = w3.eth.contract(
            address=Web3.to_checksum_address(USDC_CONTRACT),
            abi=USDC_ABI
        )
        decimals = usdc.functions.decimals().call()
        balance = usdc.functions.balanceOf(treasury.address).call()
        return balance / (10 ** decimals)
    except Exception:
        return 0.0
